"""Bilibili deep content extraction: metadata, external links, chapters, subtitles, comments+subreplies, danmaku."""

from __future__ import annotations

import datetime
import re
import xml.etree.ElementTree as ET
import zlib
from collections import defaultdict
from typing import Any, Optional

from .client import BilibiliClient

URL_RE = re.compile(r"https?://[^\s<>\"'\]\)）}，。；！？]+", re.IGNORECASE)
GITHUB_BARE_RE = re.compile(r"(?:github\.com|gitee\.com)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", re.IGNORECASE)


def format_timestamp(seconds: float) -> str:
    sec = max(0, int(float(seconds or 0)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def extract_links_from_text(text: str, source: str = "description") -> list[dict[str, str]]:
    if not text:
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    candidates: list[str] = []
    for match in URL_RE.findall(text):
        candidates.append(match.rstrip(".,;:!?\"'）)】"))
    for match in GITHUB_BARE_RE.findall(text):
        candidates.append("https://" + match.rstrip(".,;:!?\"'）)】"))

    for url in candidates:
        low = url.lower()
        if "hdslb.com" in low:
            continue
        if "bilibili.com" in low and not any(seg in low for seg in ("/toy/", "/read/", "/opus/", "mall.bilibili.com")):
            continue
        if low in seen:
            continue
        seen.add(low)

        kind = "web"
        if "github.com/" in low:
            kind = "github"
        elif "gitee.com/" in low:
            kind = "gitee"
        elif "bilibili.com/toy/" in low:
            kind = "bili_project"
        elif "bilibili.com/read/" in low or "bilibili.com/opus/" in low:
            kind = "bili_article"
        elif "b23.tv/" in low:
            kind = "short_link"
        elif any(d in low for d in ("docs.", "readthedocs", "notion.", "yuque.", "feishu.")):
            kind = "docs"
        elif any(d in low for d in ("pan.baidu", "123pan", "quark.cn", "lanzou", "aliyundrive")):
            kind = "cloud_drive"
        found.append({"url": url, "kind": kind, "source": source})
    return found


def resolve_part_info(video_data: dict[str, Any], part: int) -> tuple[int, int, str, int]:
    """Return `(cid, duration_sec, part_title, actual_part)` for 1-indexed `part`."""
    pages = video_data.get("pages") if isinstance(video_data.get("pages"), list) else []
    idx = max(0, int(part) - 1)
    if 0 <= idx < len(pages) and isinstance(pages[idx], dict) and pages[idx].get("cid"):
        pg = pages[idx]
        return (
            int(pg["cid"]),
            int(pg.get("duration") or video_data.get("duration") or 0),
            str(pg.get("part") or "").strip(),
            idx + 1,
        )
    if pages and isinstance(pages[0], dict) and pages[0].get("cid"):
        pg = pages[0]
        return (
            int(pg["cid"]),
            int(pg.get("duration") or video_data.get("duration") or 0),
            str(pg.get("part") or "").strip(),
            1,
        )
    return int(video_data.get("cid") or 0), int(video_data.get("duration") or 0), "", 1


def fetch_video_view(client: BilibiliClient, *, bvid: str = "", aid: str = "") -> dict[str, Any]:
    params: dict[str, Any] = {}
    if bvid:
        params["bvid"] = bvid
    elif aid:
        params["aid"] = aid
    else:
        raise ValueError("Missing bvid or aid")
    resp = client.get_json("https://api.bilibili.com/x/web-interface/view", params=params)
    if resp.get("code") != 0 or not isinstance(resp.get("data"), dict):
        raise RuntimeError(f"获取视频信息失败 (code={resp.get('code')}: {resp.get('message') or ''})")
    return resp["data"]


def fetch_video_tags(client: BilibiliClient, aid: int) -> list[str]:
    try:
        resp = client.get_json("https://api.bilibili.com/x/tag/archive/tags", params={"aid": aid})
        if resp.get("code") == 0 and isinstance(resp.get("data"), list):
            return [str(t.get("tag_name") or "").strip() for t in resp["data"] if t.get("tag_name")]
    except Exception:
        pass
    return []


def fetch_player_info(client: BilibiliClient, *, bvid: str, cid: int) -> dict[str, Any]:
    try:
        resp = client.get_json(
            "https://api.bilibili.com/x/player/wbi/v2",
            params={"bvid": bvid, "cid": cid},
            use_wbi=True,
        )
        if resp.get("code") == 0 and isinstance(resp.get("data"), dict):
            return resp["data"]
    except Exception:
        pass
    return {}


def extract_chapters(player_data: dict[str, Any]) -> list[dict[str, Any]]:
    vps = player_data.get("view_points") or []
    chapters: list[dict[str, Any]] = []
    for vp in vps:
        if not isinstance(vp, dict):
            continue
        start = int(vp.get("from") or 0)
        title = str(vp.get("content") or "").strip()
        if title:
            chapters.append({"start_sec": start, "timestamp": format_timestamp(start), "title": title})
    return chapters


def pick_subtitle_track(subtitles: list[dict[str, Any]] | None) -> Optional[dict[str, Any]]:
    tracks = [s for s in (subtitles or []) if isinstance(s, dict) and (s.get("subtitle_url") or "").strip()]
    if not tracks:
        return None
    for lan in ("zh", "zh-Hans", "zh-CN"):
        for t in tracks:
            if t.get("lan") == lan:
                return t
    for t in tracks:
        if t.get("lan") == "ai-zh":
            return t
    return tracks[0]


def fetch_subtitles(
    client: BilibiliClient,
    video_data: dict[str, Any],
    player_data: dict[str, Any],
) -> tuple[list[dict[str, Any]], str, bool]:
    """Return `(segments, source_label, need_login_subtitle)`."""
    sub_info = player_data.get("subtitle") if isinstance(player_data.get("subtitle"), dict) else {}
    sub_list = sub_info.get("subtitles") or (video_data.get("subtitle") or {}).get("list") or []
    need_login = bool(player_data.get("need_login_subtitle"))

    track = pick_subtitle_track(sub_list)
    if not track:
        return [], "none", need_login

    sub_url = str(track.get("subtitle_url") or "").strip()
    if sub_url.startswith("//"):
        sub_url = "https:" + sub_url
    elif not sub_url.startswith(("http://", "https://")):
        return [], "none", need_login

    # Never attach Bilibili cookies when fetching subtitle JSON from CDN
    bcc = client.get_json(sub_url, attach_cookie=False)
    body = bcc.get("body") if isinstance(bcc, dict) else None
    if not isinstance(body, list) or not body:
        return [], "none", need_login

    segments: list[dict[str, Any]] = []
    for item in body:
        if not isinstance(item, dict):
            continue
        content = " ".join(str(item.get("content") or "").split())
        if not content:
            continue
        start = float(item.get("from") or 0.0)
        end = float(item.get("to") or start)
        segments.append(
            {
                "start_sec": round(start, 2),
                "end_sec": round(end, 2),
                "timestamp": format_timestamp(start),
                "text": content,
            }
        )
    lan = str(track.get("lan") or "unknown")
    return segments, f"subtitle:{lan}", need_login


def _extract_comment_images(reply: dict[str, Any]) -> list[str]:
    pics = (reply.get("content") or {}).get("pictures") or []
    return [str(p.get("img_src") or "").strip() for p in pics if isinstance(p, dict) and p.get("img_src")]


def _fetch_subreplies(
    client: BilibiliClient,
    aid: int,
    root_rpid: int,
    *,
    max_subreplies: int = 10,
) -> list[dict[str, Any]]:
    subs: list[dict[str, Any]] = []
    pn = 1
    try:
        while len(subs) < max_subreplies and pn <= 4:
            ps = min(20, max_subreplies - len(subs))
            data = client.get_json(
                "https://api.bilibili.com/x/v2/reply/reply",
                params={"type": 1, "oid": aid, "root": root_rpid, "pn": pn, "ps": ps},
                use_wbi=False,
            )
            if data.get("code") != 0:
                break
            replies = (data.get("data") or {}).get("replies") or []
            if not replies:
                break
            for r in replies:
                if len(subs) >= max_subreplies:
                    break
                member = r.get("member") or {}
                content = str((r.get("content") or {}).get("message") or "").strip()
                if not content:
                    continue
                subs.append(
                    {
                        "rpid": r.get("rpid"),
                        "author": str(member.get("uname") or ""),
                        "like": int(r.get("like") or 0),
                        "ctime": int(r.get("ctime") or 0),
                        "content": content,
                        "images": _extract_comment_images(r),
                    }
                )
            if len(replies) < ps:
                break
            pn += 1
    except Exception:
        pass
    return subs


def fetch_comments(
    client: BilibiliClient,
    aid: int,
    *,
    max_pages: int = 5,
    max_comments: int = 120,
    max_subreply_roots: int = 25,
    max_subreplies_per_root: int = 10,
) -> list[dict[str, Any]]:
    """Fetch pinned + paginated hot comments + second-level replies (楼中楼)."""
    comments: list[dict[str, Any]] = []
    seen_rpids: set[int] = set()
    cursor_next = 0

    def _add_reply(r: dict[str, Any], *, pinned: bool = False) -> None:
        rpid = int(r.get("rpid") or 0)
        if rpid and rpid in seen_rpids:
            return
        content = str((r.get("content") or {}).get("message") or "").strip()
        if not content:
            return
        if rpid:
            seen_rpids.add(rpid)
        member = r.get("member") or {}
        inline_subs: list[dict[str, Any]] = []
        for sr in r.get("replies") or []:
            sm = sr.get("member") or {}
            sc = str((sr.get("content") or {}).get("message") or "").strip()
            if sc:
                inline_subs.append(
                    {
                        "rpid": sr.get("rpid"),
                        "author": str(sm.get("uname") or ""),
                        "like": int(sr.get("like") or 0),
                        "ctime": int(sr.get("ctime") or 0),
                        "content": sc,
                        "images": _extract_comment_images(sr),
                    }
                )
        comments.append(
            {
                "rpid": rpid,
                "author": str(member.get("uname") or ""),
                "like": int(r.get("like") or 0),
                "rcount": int(r.get("rcount") or len(inline_subs)),
                "ctime": int(r.get("ctime") or 0),
                "pinned": pinned,
                "content": content,
                "images": _extract_comment_images(r),
                "subreplies": inline_subs,
            }
        )

    for page_idx in range(max(1, max_pages)):
        if len(comments) >= max_comments:
            break
        try:
            data = client.get_json(
                "https://api.bilibili.com/x/v2/reply/wbi/main",
                params={"type": 1, "oid": aid, "mode": 3, "next": cursor_next, "plat": 1},
                use_wbi=True,
            )
        except Exception:
            break
        if data.get("code") != 0 or not isinstance(data.get("data"), dict):
            break
        d = data["data"]
        if page_idx == 0:
            top_replies = (d.get("top_replies") or []) + (
                [(d.get("top") or {}).get("upper")] if isinstance(d.get("top"), dict) and (d.get("top") or {}).get("upper") else []
            )
            for tr in top_replies:
                if isinstance(tr, dict):
                    _add_reply(tr, pinned=True)
        replies = d.get("replies") or []
        if not replies:
            break
        for r in replies:
            if len(comments) >= max_comments:
                break
            if isinstance(r, dict):
                _add_reply(r, pinned=False)
        cursor = d.get("cursor") or {}
        if cursor.get("is_end"):
            break
        nxt = cursor.get("next")
        if nxt is None or nxt == cursor_next:
            break
        cursor_next = int(nxt)

    # Enrich pinned + highest-engagement root comments with deeper subreplies
    ranked = sorted(
        comments,
        key=lambda c: (1 if c["pinned"] else 0, c["like"], c["rcount"]),
        reverse=True,
    )
    enriched = 0
    for c in ranked:
        if enriched >= max_subreply_roots:
            break
        if c["rpid"] and c["rcount"] > len(c["subreplies"]):
            fetched_subs = _fetch_subreplies(client, aid, c["rpid"], max_subreplies=max_subreplies_per_root)
            if fetched_subs:
                c["subreplies"] = fetched_subs
            enriched += 1

    return comments


def parse_danmaku_xml(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Decompress (if raw deflate) and parse Bilibili XML danmaku list sorted by video time."""
    if not raw_bytes:
        return []
    xml_bytes = raw_bytes
    if not raw_bytes.lstrip().startswith(b"<"):
        try:
            xml_bytes = zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
        except zlib.error:
            try:
                xml_bytes = zlib.decompress(raw_bytes)
            except zlib.error:
                return []
    try:
        root = ET.fromstring(xml_bytes.decode("utf-8", errors="ignore"))
    except ET.ParseError:
        return []
    items: list[dict[str, Any]] = []
    for elem in root.findall("d"):
        txt = (elem.text or "").strip()
        if not txt:
            continue
        p_attr = (elem.attrib.get("p") or "").split(",")
        try:
            t_sec = float(p_attr[0]) if p_attr else 0.0
        except ValueError:
            t_sec = 0.0
        items.append({"time_sec": round(max(0.0, t_sec), 2), "timestamp": format_timestamp(t_sec), "text": txt})
    items.sort(key=lambda x: x["time_sec"])
    return items


def compute_danmaku_peaks(
    danmaku: list[dict[str, Any]],
    *,
    bucket_seconds: int = 15,
    top_k: int = 8,
    samples_per_peak: int = 8,
) -> list[dict[str, Any]]:
    """Aggregate danmaku into time buckets and return top density spikes with representative samples."""
    if not danmaku:
        return []
    buckets: dict[int, list[str]] = defaultdict(list)
    for d in danmaku:
        b = int(float(d.get("time_sec") or 0.0) // bucket_seconds)
        buckets[b].append(str(d.get("text") or "").strip())

    ranked = sorted(buckets.items(), key=lambda kv: len(kv[1]), reverse=True)
    selected: list[tuple[int, list[str]]] = []
    for b_idx, texts in ranked:
        if len(selected) >= top_k:
            break
        # Avoid picking immediately adjacent buckets when there are plenty of distinct peaks
        if any(abs(b_idx - sb) <= 1 for sb, _ in selected) and len(ranked) > top_k * 2:
            continue
        selected.append((b_idx, texts))

    selected.sort(key=lambda kv: kv[0])
    peaks: list[dict[str, Any]] = []
    for b_idx, texts in selected:
        start_s = b_idx * bucket_seconds
        end_s = start_s + bucket_seconds
        # Deduplicate while preserving frequency/order
        freq: dict[str, int] = defaultdict(int)
        for t in texts:
            if t:
                freq[t] += 1
        top_texts = [t for t, _ in sorted(freq.items(), key=lambda kv: kv[1], reverse=True)[:samples_per_peak]]
        peaks.append(
            {
                "start_sec": start_s,
                "end_sec": end_s,
                "timestamp": format_timestamp(start_s),
                "count": len(texts),
                "sample_texts": top_texts,
            }
        )
    return peaks


def fetch_danmaku(client: BilibiliClient, cid: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not cid:
        return [], []
    try:
        raw = client.get_bytes(f"https://comment.bilibili.com/{cid}.xml", attach_cookie=False)
    except Exception:
        return [], []
    items = parse_danmaku_xml(raw)
    peaks = compute_danmaku_peaks(items)
    return items, peaks


def format_pubdate(ts: Any) -> str:
    try:
        val = int(ts)
        if val <= 0:
            return ""
        dt = datetime.datetime.fromtimestamp(val, tz=datetime.timezone(datetime.timedelta(hours=8)))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""
