"""Bilibili HTTP client with WBI signing, buvid3/4 bootstrap, rate limiting and strict Cookie host isolation."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urlsplit

import httpx

from ...security import host_in, validate_public_url
from .resolve import BILI_COOKIE_HOSTS

UA_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_MIXIN_KEY_ENC_TAB = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
)


def wbi_sign(params: dict[str, Any], img_key: str, sub_key: str, *, wts: int | None = None) -> dict[str, str]:
    """Compute Bilibili WBI `wts` + `w_rid` signature."""
    raw = (img_key or "") + (sub_key or "")
    clean = {str(k): re.sub(r"[!'()*]", "", str(v)) for k, v in params.items()}
    if len(raw) < 64:
        return clean
    mixin = "".join(raw[i] for i in _MIXIN_KEY_ENC_TAB)[:32]
    clean["wts"] = str(int(time.time()) if wts is None else int(wts))
    query = urlencode(sorted(clean.items()))
    clean["w_rid"] = hashlib.md5((query + mixin).encode("utf-8")).hexdigest()
    return clean


class BilibiliClient:
    """Thread-safe Bilibili API client that strictly isolates cookies to `*.bilibili.com`."""

    def __init__(
        self,
        *,
        cookie_provider: Optional[Callable[[], str]] = None,
        min_interval: float = 0.25,
        timeout: float = 15.0,
    ) -> None:
        self._cookie_provider = cookie_provider or (lambda: "")
        self._min_interval = min_interval
        self._timeout = timeout
        self._lock = threading.Lock()
        self._last_req = 0.0
        self._buvid_cache: tuple[float, str, str] = (0.0, "", "")
        self._wbi_cache: tuple[float, str, str] = (0.0, "", "")

    def invalidate_caches(self) -> None:
        with self._lock:
            self._wbi_cache = (0.0, "", "")

    def _throttle(self) -> None:
        with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last_req)
            if wait > 0:
                time.sleep(wait)
            self._last_req = time.monotonic()

    def _fetch_buvid(self) -> tuple[str, str]:
        now = time.time()
        with self._lock:
            if self._buvid_cache[1] and now - self._buvid_cache[0] < 12 * 3600:
                return self._buvid_cache[1], self._buvid_cache[2]
        try:
            data = self.get_json("https://api.bilibili.com/x/frontend/finger/spi", attach_cookie=False)
            d = data.get("data") or {}
            b3 = str(d.get("b_3") or "").strip()
            b4 = str(d.get("b_4") or "").strip()
            if b3:
                with self._lock:
                    self._buvid_cache = (time.time(), b3, b4)
                return b3, b4
        except Exception:
            pass
        return "", ""

    def build_cookie_header(self) -> str:
        parts: list[str] = []
        user_cookie = (self._cookie_provider() or "").strip()
        if user_cookie:
            parts.append(user_cookie)
        low = user_cookie.lower()
        if "buvid3=" not in low:
            b3, b4 = self._fetch_buvid()
            if b3:
                parts.append(f"buvid3={b3}")
            if b4 and "buvid4=" not in low:
                parts.append(f"buvid4={b4}")
        return "; ".join(p.strip().rstrip(";") for p in parts if p.strip())

    def get_wbi_keys(self) -> tuple[str, str]:
        now = time.time()
        with self._lock:
            if self._wbi_cache[1] and self._wbi_cache[2] and now - self._wbi_cache[0] < 6 * 3600:
                return self._wbi_cache[1], self._wbi_cache[2]
        data = self.get_json("https://api.bilibili.com/x/web-interface/nav")
        wbi = (data.get("data") or {}).get("wbi_img") or {}
        img_k = str(wbi.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
        sub_k = str(wbi.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
        if img_k and sub_k:
            with self._lock:
                self._wbi_cache = (time.time(), img_k, sub_k)
            return img_k, sub_k
        return "", ""

    def _headers_for(self, url: str, *, referer: str, attach_cookie: bool) -> dict[str, str]:
        headers = {
            "User-Agent": UA_DESKTOP,
            "Accept": "application/json, text/plain, */*",
            "Referer": referer,
        }
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        if attach_cookie and host_in(host, BILI_COOKIE_HOSTS):
            cookie = self.build_cookie_header()
            if cookie:
                headers["Cookie"] = cookie
        return headers

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        data: Optional[dict[str, Any]] = None,
        use_wbi: bool = False,
        referer: str = "https://www.bilibili.com/",
        attach_cookie: bool = True,
        timeout: float | None = None,
    ) -> httpx.Response:
        validate_public_url(url)
        final_params = dict(params or {})
        if use_wbi:
            img_k, sub_k = self.get_wbi_keys()
            final_params = wbi_sign(final_params, img_k, sub_k)
        self._throttle()
        headers = self._headers_for(url, referer=referer, attach_cookie=attach_cookie)
        with httpx.Client(timeout=timeout or self._timeout, follow_redirects=False) as client:
            resp = client.request(method, url, params=final_params or None, data=data, headers=headers)
        resp.raise_for_status()
        return resp

    def get_json(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        use_wbi: bool = False,
        referer: str = "https://www.bilibili.com/",
        attach_cookie: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        resp = self.request(
            "GET",
            url,
            params=params,
            use_wbi=use_wbi,
            referer=referer,
            attach_cookie=attach_cookie,
            timeout=timeout,
        )
        return resp.json()

    def get_bytes(
        self,
        url: str,
        *,
        referer: str = "https://www.bilibili.com/",
        attach_cookie: bool = False,
        timeout: float | None = None,
    ) -> bytes:
        resp = self.request("GET", url, referer=referer, attach_cookie=attach_cookie, timeout=timeout)
        return resp.content
