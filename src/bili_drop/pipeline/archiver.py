"""Raw archive bundler: packages full raw transcript, comments, danmaku & metadata into a clean ZIP attachment."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from ..models import ContentBundle
from ..readers.bilibili.extract import format_timestamp


def _render_transcript_md(bundle: ContentBundle) -> str:
    lines = [
        f"# 原始口播逐字稿 — {bundle.title}",
        "",
        f"- 原链接：{bundle.canonical_url}",
        f"- UP 主：{bundle.author}",
        f"- 文稿来源：{bundle.transcript_source}",
        f"- 片段总数：{len(bundle.transcript_segments)}",
        "",
        "---",
        "",
    ]
    if not bundle.transcript_segments:
        lines.append("（本视频未获取到字幕或语音转写内容。）")
    else:
        for seg in bundle.transcript_segments:
            ts = seg.get("timestamp") or format_timestamp(seg.get("start_sec") or 0)
            txt = str(seg.get("text") or "").strip()
            if txt:
                lines.append(f"- `[{ts}]` {txt}")
    return "\n".join(lines) + "\n"


def _render_comments_md(bundle: ContentBundle) -> str:
    lines = [
        f"# 原始评论区归档 — {bundle.title}",
        "",
        f"- 原链接：{bundle.canonical_url}",
        f"- 已抓取主评论数：{len(bundle.comments)}",
        "",
        "---",
        "",
    ]
    if not bundle.comments:
        lines.append("（未抓取到评论数据。）")
    else:
        for idx, c in enumerate(bundle.comments, 1):
            pin = " 【UP 置顶】" if c.get("pinned") else ""
            lines.append(f"## {idx}. {c.get('author', '匿名')}{pin}（赞 {c.get('like', 0)} · 回复 {c.get('rcount', 0)}）")
            lines.append("")
            lines.append(str(c.get("content") or "").strip())
            if c.get("images"):
                lines.append("")
                lines.append("附图：" + " ".join(c["images"]))
            subs = c.get("subreplies") or []
            if subs:
                lines.append("")
                lines.append("**楼中楼回复：**")
                for sr in subs:
                    lines.append(f"- **{sr.get('author', '匿名')}**（赞 {sr.get('like', 0)}）：{str(sr.get('content') or '').strip()}")
            lines.append("")
    return "\n".join(lines) + "\n"


def _render_danmaku_txt(bundle: ContentBundle) -> str:
    lines = [
        f"# 原始弹幕归档 — {bundle.title}",
        f"# 原链接：{bundle.canonical_url}",
        f"# 弹幕总数：{len(bundle.danmaku)}",
        "",
    ]
    if not bundle.danmaku:
        lines.append("（未抓取到弹幕数据。）")
    else:
        for d in bundle.danmaku:
            ts = d.get("timestamp") or format_timestamp(d.get("time_sec") or 0)
            txt = str(d.get("text") or "").strip()
            if txt:
                lines.append(f"[{ts}] {txt}")
    return "\n".join(lines) + "\n"


def _render_metadata_json(bundle: ContentBundle) -> str:
    payload = {
        "platform": bundle.platform,
        "canonical_id": bundle.canonical_id,
        "part": bundle.part,
        "part_title": bundle.part_title,
        "canonical_url": bundle.canonical_url,
        "title": bundle.title,
        "author": bundle.author,
        "published_at": bundle.published_at,
        "duration_sec": bundle.duration_sec,
        "category": bundle.category,
        "tags": bundle.tags,
        "stats": bundle.stats,
        "description": bundle.description,
        "external_links": bundle.external_links,
        "chapters": bundle.chapters,
        "transcript_source": bundle.transcript_source,
        "danmaku_peaks": bundle.danmaku_peaks,
        "warnings": bundle.warnings,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def build_raw_archive_zip(bundle: ContentBundle, out_dir: Path) -> Path:
    """Create `{canonical_id}_p{part}_raw_archive.zip` containing all raw extracted data."""
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(ch for ch in bundle.canonical_id if ch.isalnum() or ch in ("-", "_")) or "video"
    suffix = f"_p{bundle.part}" if bundle.part > 1 else ""
    zip_path = out_dir / f"{safe_id}{suffix}_raw_archive.zip"

    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("01_transcript.md", _render_transcript_md(bundle).encode("utf-8"))
        zf.writestr("02_comments.md", _render_comments_md(bundle).encode("utf-8"))
        zf.writestr("03_danmaku.txt", _render_danmaku_txt(bundle).encode("utf-8"))
        zf.writestr("04_metadata.json", _render_metadata_json(bundle).encode("utf-8"))

    return zip_path
