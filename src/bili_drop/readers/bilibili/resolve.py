"""Share text parsing, b23.tv short-link SSRF-safe expansion, and BV/av + multi-P normalization."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from ...security import SecurityError, host_in, resolve_safe_redirects
from ..base import ReaderError, ResolvedTarget

BILI_COOKIE_HOSTS = ("bilibili.com",)
BILI_SHORT_HOSTS = ("b23.tv", "bili2233.cn", "acg.tv")
BILI_ALL_HOSTS = (*BILI_COOKIE_HOSTS, *BILI_SHORT_HOSTS)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)）}，。；！？]+", re.IGNORECASE)
_BVID_PATH_RE = re.compile(r"/(?:video|s/video)/(BV[0-9A-Za-z]{10})", re.IGNORECASE)
_BVID_BARE_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")
_AVID_PATH_RE = re.compile(r"/(?:video|s/video)/av(\d+)", re.IGNORECASE)
_AVID_BARE_RE = re.compile(r"\bav(\d{4,})\b", re.IGNORECASE)


def _positive_int(val: str, default: int = 1) -> int:
    try:
        n = int(str(val).strip())
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def extract_first_url(text: str) -> str:
    m = _URL_RE.search(text or "")
    if not m:
        return ""
    return m.group(0).rstrip(".,;:!?\"'）)】")


def is_bilibili_input(raw_input: str) -> bool:
    s = (raw_input or "").strip()
    if not s:
        return False
    url = extract_first_url(s)
    if url:
        try:
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
        except ValueError:
            host = ""
        if host_in(host, BILI_ALL_HOSTS):
            return True
    return bool(_BVID_BARE_RE.search(s) or _AVID_BARE_RE.search(s))


def parse_bilibili_url(url: str) -> dict[str, str | int] | None:
    """Parse canonical Bilibili video URL into {bvid, aid, part}."""
    try:
        p = urlsplit((url or "").strip())
    except ValueError:
        return None
    host = (p.hostname or "").lower().rstrip(".")
    if not host_in(host, BILI_COOKIE_HOSTS):
        return None
    path = p.path or ""
    qs = parse_qs(p.query)
    part = _positive_int((qs.get("p") or qs.get("page") or ["1"])[0], 1)

    if host == "live.bilibili.com":
        raise ReaderError("暂不支持 B 站直播间链接，请分享具体视频链接")
    if path.startswith("/bangumi/"):
        raise ReaderError("暂不支持番剧/影视剧链接（版权受限），请分享 UP 主投稿视频")

    m_bv = _BVID_PATH_RE.search(path)
    if m_bv:
        bvid = "BV" + m_bv.group(1)[2:]
        return {"bvid": bvid, "aid": "", "part": part}

    m_av = _AVID_PATH_RE.search(path)
    if m_av:
        return {"bvid": "", "aid": m_av.group(1), "part": part}

    bv_q = (qs.get("bvid") or [""])[0].strip()
    if bv_q and len(bv_q) == 12 and bv_q.lower().startswith("bv"):
        return {"bvid": "BV" + bv_q[2:], "aid": "", "part": part}

    av_q = (qs.get("aid") or qs.get("avid") or [""])[0].strip()
    if av_q.isdigit():
        return {"bvid": "", "aid": av_q, "part": part}

    return None


def resolve_bilibili_input(
    raw_input: str,
    *,
    redirect_resolver=resolve_safe_redirects,
    aid_to_bvid=None,
) -> ResolvedTarget:
    """Extract, expand short links safely, and normalize a Bilibili video target."""
    text = (raw_input or "").strip()
    if not text:
        raise ReaderError("输入内容为空，请分享或粘贴 B 站视频链接")

    url = extract_first_url(text)
    if url:
        try:
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
        except ValueError as exc:
            raise ReaderError("无法解析链接格式") from exc

        final_url = url
        if host_in(host, BILI_SHORT_HOSTS):
            try:
                final_url = redirect_resolver(url)
            except SecurityError as exc:
                raise ReaderError(f"链接安全校验未通过：{exc}") from exc
            except Exception as exc:
                raise ReaderError(f"展开 B 站短链失败：{exc}") from exc

        parsed = parse_bilibili_url(final_url)
        if parsed:
            bvid = str(parsed["bvid"])
            aid = str(parsed["aid"])
            part = int(parsed["part"])
            if not bvid and aid:
                if aid_to_bvid is not None:
                    bvid = aid_to_bvid(aid)
                else:
                    bvid = f"av{aid}"
            canonical_url = (
                f"https://www.bilibili.com/video/{bvid}?p={part}"
                if part > 1
                else f"https://www.bilibili.com/video/{bvid}"
            )
            return ResolvedTarget(
                platform="bilibili",
                canonical_id=bvid,
                part=part,
                canonical_url=canonical_url,
                raw_url=url,
            )

    # Fallback: bare BV or av id inside text
    m_bv = _BVID_BARE_RE.search(text)
    if m_bv:
        bvid = "BV" + m_bv.group(1)[2:]
        return ResolvedTarget(
            platform="bilibili",
            canonical_id=bvid,
            part=1,
            canonical_url=f"https://www.bilibili.com/video/{bvid}",
            raw_url=url,
        )

    m_av = _AVID_BARE_RE.search(text)
    if m_av:
        aid = m_av.group(1)
        bvid = aid_to_bvid(aid) if aid_to_bvid is not None else f"av{aid}"
        return ResolvedTarget(
            platform="bilibili",
            canonical_id=bvid,
            part=1,
            canonical_url=f"https://www.bilibili.com/video/{bvid}",
            raw_url=url,
        )

    raise ReaderError("未能从分享内容中识别出有效的 B 站视频链接或 BV 号")
