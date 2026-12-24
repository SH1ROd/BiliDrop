"""Bilibili Web QR login and RSA-OAEP-SHA256 crash-safe daily automatic cookie refresh."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import httpx
import qrcode
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from ...db import Database
from ...security import url_in
from .client import UA_DESKTOP
from .resolve import BILI_ALL_HOSTS

REFRESH_STATE_KEY = "bili_cookie_refresh"
REFRESH_INTERVAL = 86400.0
REFRESH_RETRY = 3600.0
_SESSION_COOKIES = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")
_QR_KEY_RE = re.compile(r"^[0-9A-Za-z_-]{8,128}$")
_REFRESH_CSRF_RE = re.compile(r'<div\b[^>]*\bid=["\']1-name["\'][^>]*>\s*([^<\s]+)\s*</div>', re.I)
_PERMANENT_REFRESH_CODES = (-101, -111, 86095)

# Bilibili's documented public RSA key for /correspond/1/<correspondPath>
_CORRESPOND_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""


def parse_cookie_header(cookie_header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (cookie_header or "").split(";"):
        p = part.strip()
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k, v = k.strip(), v.strip()
        if k:
            out[k] = v
    return out


def format_session_cookie(cookies: dict[str, str]) -> str:
    parts: list[str] = []
    for k in _SESSION_COOKIES:
        if cookies.get(k):
            parts.append(f"{k}={cookies[k]}")
    for k, v in cookies.items():
        if k not in _SESSION_COOKIES and v:
            parts.append(f"{k}={v}")
    return "; ".join(parts)


def cookies_from_response(resp: httpx.Response) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in resp.cookies.items():
        if name and value:
            out[name] = value
    # Also parse raw Set-Cookie headers in case of duplicate/domain attributes
    for raw in resp.headers.get_list("set-cookie"):
        head = raw.split(";", 1)[0]
        if "=" in head:
            k, v = head.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and v:
                out[k] = v
    return out


def compute_correspond_path(timestamp_ms: int | None = None, *, public_key_pem: bytes = _CORRESPOND_PUBLIC_KEY_PEM) -> str:
    """RSA-OAEP-SHA256 encrypt `refresh_<timestamp_ms>` and return lowercase hex."""
    ts = int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms)
    pub = load_pem_public_key(public_key_pem)
    ct = pub.encrypt(
        f"refresh_{ts}".encode("utf-8"),
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return ct.hex()


def extract_refresh_csrf(html: str) -> str:
    m = _REFRESH_CSRF_RE.search(html or "")
    return m.group(1).strip() if m else ""


def make_qr_data_uri(url: str) -> str:
    qr = qrcode.QRCode(border=2, box_size=6)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


class BilibiliAuthManager:
    """Manages Bilibili session storage, QR login, and crash-safe daily automatic refresh."""

    def __init__(
        self,
        session_path: Path,
        db: Database,
        *,
        on_relogin_needed: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.session_path = Path(session_path)
        self.db = db
        self._on_relogin_needed = on_relogin_needed
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()

    def load_session(self) -> dict[str, str]:
        if not self.session_path.is_file():
            return {}
        try:
            data = json.loads(self.session_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "cookie": str(data.get("cookie") or "").strip(),
                    "refresh_token": str(data.get("refresh_token") or "").strip(),
                }
        except Exception:
            pass
        return {}

    def get_cookie(self) -> str:
        return self.load_session().get("cookie", "")

    def has_session(self) -> bool:
        s = self.load_session()
        c = parse_cookie_header(s.get("cookie", ""))
        return bool(c.get("SESSDATA") and c.get("bili_jct"))

    def save_session(self, cookie: str, refresh_token: str) -> None:
        """Atomically persist `cookie` and `refresh_token` with 0600 permissions."""
        parsed = parse_cookie_header(cookie)
        rt = (refresh_token or "").strip()
        if not parsed.get("SESSDATA") or not parsed.get("bili_jct"):
            raise ValueError("B站登录 Cookie 不完整（缺少 SESSDATA 或 bili_jct）")
        if not rt:
            raise ValueError("B站刷新令牌 refresh_token 为空")
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "cookie": format_session_cookie(parsed),
                "refresh_token": rt,
                "saved_at": round(time.time(), 1),
            },
            ensure_ascii=False,
            indent=2,
        )
        tmp = self.session_path.with_suffix(".json.tmp")
        with self._lock:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.replace(tmp, self.session_path)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

    def clear_session(self) -> None:
        with self._lock:
            self.session_path.unlink(missing_ok=True)
        self.db.set_state(
            REFRESH_STATE_KEY,
            {"checked_at": 0.0, "refreshed_at": 0.0, "needs_relogin": False, "error": "", "alert_sent": False},
        )

    def check_login(self, *, timeout: float = 10.0) -> dict[str, Any]:
        cookie = self.get_cookie()
        state = self.db.get_state(REFRESH_STATE_KEY) or {}
        if not cookie:
            return {
                "logged_in": False,
                "uname": "",
                "detail": "未登录：可抓取公开视频与公开字幕，登录可解锁 AI 字幕与更高画质/稳定性",
                "refresh_state": state,
            }
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                resp = client.get(
                    "https://api.bilibili.com/x/web-interface/nav",
                    headers={"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/", "Cookie": cookie},
                )
            data = resp.json()
            d = data.get("data") or {}
            if d.get("isLogin"):
                return {
                    "logged_in": True,
                    "uname": str(d.get("uname") or ""),
                    "mid": d.get("mid"),
                    "detail": f"已登录：{d.get('uname')}",
                    "refresh_state": state,
                }
            return {
                "logged_in": False,
                "uname": "",
                "detail": "登录态已失效，请重新扫码登录",
                "refresh_state": state,
            }
        except Exception as exc:
            return {
                "logged_in": False,
                "uname": "",
                "detail": f"检查登录状态失败：{exc}",
                "refresh_state": state,
            }

    def qr_start(self, *, timeout: float = 10.0) -> dict[str, str]:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
                headers={"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/"},
            )
        data = resp.json()
        d = data.get("data") if isinstance(data.get("data"), dict) else {}
        url = str(d.get("url") or "").strip()
        key = str(d.get("qrcode_key") or "").strip()
        if data.get("code") != 0 or not url or not _QR_KEY_RE.fullmatch(key) or not url_in(url, BILI_ALL_HOSTS):
            raise RuntimeError(f"申请 B 站登录二维码失败 (code={data.get('code')})")
        return {"token": key, "url": url, "qr_data_uri": make_qr_data_uri(url)}

    def qr_poll(self, token: str, *, timeout: float = 10.0) -> dict[str, str]:
        key = (token or "").strip()
        if not _QR_KEY_RE.fullmatch(key):
            raise ValueError("无效的二维码标识")
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?" + urlencode({"qrcode_key": key}),
                headers={"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/"},
            )
        data = resp.json()
        if data.get("code") != 0 or not isinstance(data.get("data"), dict):
            raise RuntimeError(f"查询 B 站扫码状态失败 (code={data.get('code')})")
        d = data["data"]
        code = d.get("code")
        if code == 86101:
            return {"state": "waiting", "detail": "请使用手机哔哩哔哩 App 扫码"}
        if code == 86090:
            return {"state": "scanned", "detail": "已扫码，请在手机上点击确认登录"}
        if code == 86038:
            return {"state": "expired", "detail": "二维码已过期，请刷新重试"}
        if code == 0:
            cookies = cookies_from_response(resp)
            rt = str(d.get("refresh_token") or "").strip()
            if not cookies.get("SESSDATA") or not cookies.get("bili_jct") or not rt:
                raise RuntimeError("B 站登录成功但响应缺少必要 Cookie 或 refresh_token")
            self.save_session(format_session_cookie(cookies), rt)
            now = time.time()
            self.db.set_state(
                REFRESH_STATE_KEY,
                {"checked_at": now, "refreshed_at": now, "needs_relogin": False, "error": "", "alert_sent": False},
            )
            return {"state": "ok", "detail": "B 站登录成功"}
        raise RuntimeError(f"B 站扫码状态异常 (code={code}: {d.get('message') or ''})")

    def _mark_relogin_needed(self, prev: dict[str, Any], detail: str, now: float) -> None:
        alert_sent = bool(prev.get("alert_sent"))
        if not alert_sent and self._on_relogin_needed is not None:
            try:
                self._on_relogin_needed(detail)
                alert_sent = True
            except Exception:
                pass
        self.db.set_state(
            REFRESH_STATE_KEY,
            {
                "checked_at": now,
                "refreshed_at": float(prev.get("refreshed_at") or 0.0),
                "needs_relogin": True,
                "error": detail[:300],
                "error_at": now,
                "alert_sent": alert_sent,
            },
        )

    def maybe_refresh_cookie(
        self,
        *,
        force: bool = False,
        now: float | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Check daily (or when forced) whether Bilibili wants a cookie refresh and rotate crash-safely."""
        if not self._refresh_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            ts = time.time() if now is None else float(now)
            session = self.load_session()
            cookie = session.get("cookie", "")
            old_rt = session.get("refresh_token", "")
            if not cookie or not old_rt:
                return {"status": "skipped", "reason": "no_session"}

            prev = self.db.get_state(REFRESH_STATE_KEY) or {}
            if prev.get("needs_relogin") and not force:
                return {"status": "skipped", "reason": "needs_relogin"}
            checked_at = float(prev.get("checked_at") or 0.0)
            if not force and checked_at > 0 and ts - checked_at < REFRESH_INTERVAL:
                return {"status": "skipped", "reason": "recent"}
            if not force and ts - float(prev.get("error_at") or 0.0) < REFRESH_RETRY:
                return {"status": "skipped", "reason": "retry_later"}

            old_cookies = parse_cookie_header(cookie)
            old_csrf = old_cookies.get("bili_jct", "")
            if not old_csrf:
                detail = "需要重新扫码登录（Cookie 缺少 bili_jct）"
                self._mark_relogin_needed(prev, detail, ts)
                return {"status": "needs_relogin", "detail": detail}

            hdrs = {"User-Agent": UA_DESKTOP, "Referer": "https://www.bilibili.com/", "Cookie": cookie}
            try:
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    info_resp = client.get(
                        "https://passport.bilibili.com/x/passport-login/web/cookie/info?"
                        + urlencode({"csrf": old_csrf}),
                        headers=hdrs,
                    )
                    info = info_resp.json()
                    if info.get("code") == -101:
                        detail = "B 站登录已失效（cookie/info code=-101），请重新扫码"
                        self._mark_relogin_needed(prev, detail, ts)
                        return {"status": "needs_relogin", "detail": detail}
                    if info.get("code") != 0 or not isinstance(info.get("data"), dict):
                        raise RuntimeError(f"cookie/info error code={info.get('code')}")

                    info_data = info["data"]
                    if not info_data.get("refresh"):
                        self.db.set_state(
                            REFRESH_STATE_KEY,
                            {
                                "checked_at": ts,
                                "refreshed_at": float(prev.get("refreshed_at") or 0.0),
                                "needs_relogin": False,
                                "error": "",
                                "alert_sent": False,
                            },
                        )
                        return {"status": "ok", "refreshed": False}

                    # Step 2: Fetch one-time refresh_csrf
                    ts_ms = int(info_data.get("timestamp") or int(ts * 1000))
                    cpath = compute_correspond_path(ts_ms)
                    corr_resp = client.get(f"https://www.bilibili.com/correspond/1/{cpath}", headers=hdrs)
                    refresh_csrf = extract_refresh_csrf(corr_resp.text)
                    if not refresh_csrf:
                        raise RuntimeError("correspond page missing refresh_csrf")

                    # Step 3: Request new cookies + refresh_token
                    ref_resp = client.post(
                        "https://passport.bilibili.com/x/passport-login/web/cookie/refresh",
                        headers=hdrs,
                        data={
                            "csrf": old_csrf,
                            "refresh_csrf": refresh_csrf,
                            "source": "main_web",
                            "refresh_token": old_rt,
                        },
                    )
                    ref = ref_resp.json()
                    ref_code = ref.get("code")
                    if ref_code in _PERMANENT_REFRESH_CODES:
                        detail = f"B 站登录已失效或刷新令牌过期（code={ref_code}），请重新扫码"
                        self._mark_relogin_needed(prev, detail, ts)
                        return {"status": "needs_relogin", "detail": detail}
                    if ref_code != 0 or not isinstance(ref.get("data"), dict):
                        raise RuntimeError(f"cookie/refresh error code={ref_code}")

                    new_rt = str(ref["data"].get("refresh_token") or "").strip()
                    new_set = cookies_from_response(ref_resp)
                    if not new_rt or not new_set.get("SESSDATA") or not new_set.get("bili_jct"):
                        raise RuntimeError("cookie/refresh 响应缺少新 Cookie 或 refresh_token")

                    merged = {**old_cookies, **new_set}
                    new_cookie = format_session_cookie(merged)
                    new_csrf = merged["bili_jct"]

                    # Step 4: Crash-safe atomic persist BEFORE retiring old session
                    self.save_session(new_cookie, new_rt)

                    # Step 5: Confirm refresh to retire old session
                    confirm_err = ""
                    try:
                        conf_resp = client.post(
                            "https://passport.bilibili.com/x/passport-login/web/confirm/refresh",
                            headers={
                                "User-Agent": UA_DESKTOP,
                                "Referer": "https://www.bilibili.com/",
                                "Cookie": new_cookie,
                            },
                            data={"csrf": new_csrf, "refresh_token": old_rt},
                        )
                        conf = conf_resp.json()
                        if conf.get("code") != 0:
                            confirm_err = f"code={conf.get('code')}"
                    except Exception as exc:
                        confirm_err = str(exc)

                    self.db.set_state(
                        REFRESH_STATE_KEY,
                        {
                            "checked_at": ts,
                            "refreshed_at": ts,
                            "needs_relogin": False,
                            "error": "",
                            "alert_sent": False,
                        },
                    )
                    return {
                        "status": "ok",
                        "refreshed": True,
                        **({"confirm_error": confirm_err} if confirm_err else {}),
                    }
            except Exception as exc:
                self.db.set_state(
                    REFRESH_STATE_KEY,
                    {
                        "checked_at": checked_at,
                        "refreshed_at": float(prev.get("refreshed_at") or 0.0),
                        "needs_relogin": False,
                        "error": f"{type(exc).__name__}: {exc}"[:300],
                        "error_at": ts,
                        "alert_sent": bool(prev.get("alert_sent")),
                    },
                )
                return {"status": "error", "detail": str(exc)}
        finally:
            self._refresh_lock.release()
