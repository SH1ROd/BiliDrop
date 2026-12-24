"""Mobile-first layered HTML renderer (Overview Map + 3-Min Brief -> Deep Notes + Mermaid PNGs -> Attachment).

Fixes applied from real QQ Mail iOS Dark Mode inspection:
- Strips any duplicate leading `# Title` and metadata blockquote produced by Pass 1.
- Renders a 0-cost 2x Retina "一图看懂" overview map PNG right at the top of Layer 1.
- Renders ```mermaid flowcharts and ```chart JSON blocks into 2x Retina PNG cards (CID inlined).
- Caps inline video keyframes at 4 highest-signal frames with soft borders that look clean in dark mode.
- Uniformly styles all clickable Bilibili timestamps including `00:00` (`?t=0`).
"""

from __future__ import annotations

import base64
import html
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from markdown_it import MarkdownIt

from ..models import BriefSummary, ContentBundle
from ..pipeline.summarizer import linkify_timestamps, parse_timestamp_to_seconds
from ..readers.bilibili.extract import format_timestamp
from .diagrams import (
    render_bar_chart,
    render_mermaid_flowchart,
    render_overview_map,
    render_section_cover,
    render_share_card,
)
from .pdf import render_continuous_pdf

_FRAME_PLACEHOLDER_RE = re.compile(r"\{\{\s*FRAME:(\d+)(?:\|([^}]*))?\s*\}\}")
_MERMAID_FENCE_RE = re.compile(r"```mermaid[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_SECTIONMAP_FENCE_RE = re.compile(r"```sectionmap[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_CHART_FENCE_RE = re.compile(r"```chart[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
_NUMBERED_H2_RE = re.compile(r"^##\s+([一二三四五六七八九十]+、|\d+[\.、])\s*(.+)$")
_MD = MarkdownIt("commonmark", {"breaks": True, "html": False}).enable("table")

MAX_BODY_KEYFRAMES = 4
MAX_MERMAID_DIAGRAMS = 8
MAX_SECTION_MAPS = 10
MAX_CHARTS = 4


@dataclass
class RenderedEmail:
    subject: str
    html_email: str           # Uses cid:... for email inline images
    html_preview: str         # Standalone offline HTML using base64 data URIs
    plain_text: str
    inline_images: list[dict[str, Any]]  # [{cid, path, filename, mime_subtype}]
    report_markdown: str = ""            # Clean standalone .md ready for Obsidian/Notion/NotebookLM
    report_md_path: Optional[str] = None
    share_card_path: Optional[str] = None
    report_pdf_path: Optional[str] = None


def build_standalone_report_markdown(
    bundle: ContentBundle,
    brief: BriefSummary,
    deep_markdown: str,
    *,
    model_info: str = "",
    repo_url: str = "",
) -> str:
    """Build a clean, self-contained Markdown report with YAML frontmatter for Obsidian/Notion/NotebookLM."""
    safe_title = (bundle.title or bundle.canonical_id).replace('"', '\\"')
    safe_author = (bundle.author or "").replace('"', '\\"')
    tags = [t for t in (brief.keywords or bundle.tags[:6]) if t]
    lines: list[str] = [
        "---",
        f'title: "{safe_title}"',
        f'author: "{safe_author}"',
        f'platform: "{bundle.platform}"',
        f'bvid: "{bundle.canonical_id}"',
        f'url: "{bundle.canonical_url}"',
    ]
    if bundle.published_at:
        lines.append(f'published_at: "{bundle.published_at}"')
    if bundle.duration_sec > 0:
        lines.append(f'duration: "{format_timestamp(bundle.duration_sec)}"')
    if tags:
        tag_yaml = ", ".join(f'"{t.replace(chr(34), "")}"' for t in tags[:8])
        lines.append(f"tags: [{tag_yaml}]")
    lines.append('generated_by: "BiliDrop"')
    if model_info:
        lines.append(f'model: "{model_info}"')
    lines.append("---")
    lines.append("")
    lines.append(f"# {bundle.title or bundle.canonical_id}")
    lines.append("")
    meta_parts = [f"**UP 主**：{bundle.author or '未知'}"]
    if bundle.duration_sec > 0:
        meta_parts.append(f"**时长**：{format_timestamp(bundle.duration_sec)}")
    if bundle.published_at:
        meta_parts.append(f"**发布**：{bundle.published_at}")
    meta_parts.append(f"**原视频**：[{bundle.canonical_id or '直达链接'}]({bundle.canonical_url})")
    lines.append("> " + " ｜ ".join(meta_parts))
    lines.append("")

    # Layer 1: 3-Minute Brief
    lines.append("## 3 分钟速览")
    lines.append("")
    if brief.one_liner:
        lines.append(f"**一句话结论**：{brief.one_liner}")
        lines.append("")
    if brief.worth_watching:
        lines.append(f"- **观影建议**：{brief.worth_watching}")
    if brief.audience:
        lines.append(f"- **适合人群**：{brief.audience}")
    if brief.pitfall_alert:
        lines.append(f"- **避坑与反转提醒**：{brief.pitfall_alert}")
    if brief.worth_watching or brief.audience or brief.pitfall_alert:
        lines.append("")
    if brief.quick_takeaways:
        for idx, tk in enumerate(brief.quick_takeaways[:6], 1):
            ts_md = ""
            if tk.timestamp:
                sec = parse_timestamp_to_seconds(tk.timestamp)
                ts_md = f" ([{tk.timestamp}]({bundle.timestamp_url(sec)}))"
            lines.append(f"{idx}. **{tk.title}**{ts_md}：{tk.detail}")
        lines.append("")

    # Layer 2: Clean Deep Notes (strip raw {{FRAME:...}} and internal ```sectionmap blocks)
    cleaned_deep = strip_duplicate_lead_header(deep_markdown)
    cleaned_deep = _SECTIONMAP_FENCE_RE.sub("", cleaned_deep)
    cleaned_deep = _FRAME_PLACEHOLDER_RE.sub(
        lambda m: (f"> *[关键画面 #{m.group(1)}] {(m.group(2) or '').strip()}*\n" if (m.group(2) or "").strip() else ""),
        cleaned_deep,
    )
    cleaned_deep = linkify_timestamps(cleaned_deep, bundle)
    cleaned_deep = normalize_cjk_strong_markdown(cleaned_deep)
    cleaned_deep = re.sub(r"\n{3,}", "\n\n", cleaned_deep).strip()

    lines.append("---")
    lines.append("")
    lines.append(cleaned_deep)
    lines.append("")
    lines.append("---")
    lines.append("")
    attr = "由 **BiliDrop** 自动生成 · 本研报基于公开页面信息由 AI 辅助整理，仅供个人学习归档使用。"
    if repo_url:
        attr += f" 项目开源地址：<{repo_url}>"
    lines.append(f"*{attr}*")
    lines.append("")
    return "\n".join(lines)


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _format_num(n: int) -> str:
    if n >= 10000:
        return f"{n / 10000:.1f}万"
    return f"{n:,}"


def _transcript_badge(source: str) -> str:
    if source.startswith("subtitle:"):
        lan = source.split(":", 1)[1]
        return f"官方字幕 ({lan})"
    if source.startswith("asr:"):
        return "语音转写 (ASR)"
    return "无口播文稿"


def _file_data_uri(path: Path) -> str:
    subtype = "png" if path.suffix.lower() == ".png" else "jpeg"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/{subtype};base64,{b64}"


_CODE_SPAN_OR_FENCE_RE = re.compile(r"(```[\s\S]*?```|`[^`\n]+`)")
_STRONG_SPAN_RE = re.compile(r"(?<!\*)\*\*([^*\n]+?)\*\*(?!\*)")


def _is_punct(ch: str) -> bool:
    return bool(ch) and unicodedata.category(ch).startswith(("P", "S"))


def normalize_cjk_strong_markdown(markdown_text: str) -> str:
    """Fix CommonMark flanking-delimiter edge cases where CJK punctuation breaks `**...**` bolding.

    In strict CommonMark (markdown-it-py), `**【课代表】**社会观察所` fails to render as `<strong>`
    because closing `**` is preceded by punctuation (`】`) and immediately followed by a letter (`社`).
    Adding a clean space on the non-flanking boundary guarantees proper `<strong>` rendering without
    touching code fences or inline code spans.
    """
    text = markdown_text or ""
    if "**" not in text:
        return text

    def _fix_prose(chunk: str) -> str:
        out: list[str] = []
        last = 0
        for m in _STRONG_SPAN_RE.finditer(chunk):
            inner = m.group(1)
            start, end = m.span()
            before = chunk[start - 1] if start > 0 else ""
            after = chunk[end] if end < len(chunk) else ""

            need_left_space = (
                bool(before)
                and not before.isspace()
                and not _is_punct(before)
                and _is_punct(inner[0])
            )
            need_right_space = (
                bool(after)
                and not after.isspace()
                and not _is_punct(after)
                and _is_punct(inner[-1])
            )

            out.append(chunk[last:start])
            if need_left_space:
                out.append(" ")
            out.append(f"**{inner}**")
            if need_right_space:
                out.append(" ")
            last = end
        out.append(chunk[last:])
        return "".join(out)

    parts = _CODE_SPAN_OR_FENCE_RE.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _fix_prose(parts[i])
    return "".join(parts)


def strip_duplicate_lead_header(markdown_text: str) -> str:
    """Remove any accidental leading `# Title` and duplicate metadata blockquote from Pass 1 output."""
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    # Drop leading H1 (`# ...`) if present
    if idx < len(lines) and re.match(r"^#\s+\S", lines[idx]):
        idx += 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
        # Drop immediately following metadata blockquote (contains UP主/链接/时长/播放)
        bq_start = idx
        bq_lines: list[str] = []
        while idx < len(lines) and lines[idx].lstrip().startswith(">"):
            bq_lines.append(lines[idx])
            idx += 1
        bq_joined = "\n".join(bq_lines)
        if bq_lines and any(k in bq_joined for k in ("bilibili.com", "UP 主", "UP主", "播放", "发布时间", "视频链接")):
            while idx < len(lines) and not lines[idx].strip():
                idx += 1
        else:
            idx = bq_start
    return "\n".join(lines[idx:]).strip()


def _apply_inline_email_styles(body_html: str) -> str:
    """Inject email-client-safe inline CSS (compatible with QQ Mail iOS Dark Mode & Gmail)."""
    replacements = [
        (
            "<h1>",
            '<h2 style="margin:22px 0 10px 0;padding:0 0 6px 0;font-size:18px;line-height:1.4;'
            'color:#1B3B5A;border-bottom:2px solid #CBD5E1;font-weight:700;">',
        ),
        ("</h1>", "</h2>"),
        (
            "<h2>",
            '<h2 style="margin:26px 0 12px 0;padding:0 0 6px 0;font-size:17px;line-height:1.4;'
            'color:#1B3B5A;border-bottom:2px solid #DCE4EE;font-weight:700;">',
        ),
        (
            "<h3>",
            '<h3 style="margin:20px 0 8px 0;padding-left:9px;border-left:3px solid #2563EB;'
            'font-size:15px;line-height:1.45;color:#1E3A5F;font-weight:700;">',
        ),
        (
            "<p>",
            '<p style="margin:0 0 11px 0;font-size:15px;line-height:1.75;color:#2C3440;">',
        ),
        (
            "<ul>",
            '<ul style="margin:0 0 14px 0;padding-left:19px;color:#2C3440;font-size:15px;line-height:1.72;">',
        ),
        (
            "<ol>",
            '<ol style="margin:0 0 14px 0;padding-left:19px;color:#2C3440;font-size:15px;line-height:1.72;">',
        ),
        (
            "<li>",
            '<li style="margin:0 0 8px 0;">',
        ),
        (
            "<blockquote>",
            '<blockquote style="margin:12px 0 14px 0;padding:10px 14px;background:#F4F7FA;'
            'border-left:3px solid #1B3B5A;border-radius:0 6px 6px 0;color:#475467;font-size:14px;line-height:1.68;">',
        ),
        (
            "<table>",
            '<table width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="width:100%;border-collapse:collapse;margin:14px 0 16px 0;font-size:13px;line-height:1.5;'
            'table-layout:auto;border:1px solid #DCE4EE;">',
        ),
        (
            "<th>",
            '<th align="left" style="padding:8px 8px;background:#EDF2F7;color:#1B3B5A;'
            'border-bottom:2px solid #94A3B8;font-weight:700;word-break:break-word;">',
        ),
        (
            "<td>",
            '<td style="padding:8px 8px;border-bottom:1px solid #E2E8F0;color:#2C3440;'
            'vertical-align:top;word-break:break-word;">',
        ),
        (
            "<code>",
            '<code style="background:#EEF2F6;color:#B84A39;padding:1px 5px;border-radius:4px;'
            'font-family:Consolas,Menlo,monospace;font-size:13px;word-break:break-word;overflow-wrap:anywhere;">',
        ),
        (
            "<pre>",
            '<pre style="background:#F8FAFC;border:1px solid #DCE4EE;border-radius:6px;padding:12px;'
            'overflow-x:auto;font-size:12px;line-height:1.55;margin:12px 0;'
            'white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere;">',
        ),
        (
            "<hr />",
            '<hr style="border:none;border-top:1px solid #DCE4EE;margin:20px 0;" />',
        ),
    ]
    out = body_html
    for old, new in replacements:
        out = out.replace(old, new)
    # Whisper-quiet, lightweight clickable timestamp links in body prose (no bulky solid boxes!)
    out = re.sub(
        r'<a href="(https://www\.bilibili\.com/video/[^"]*\?[^"]*t=\d+[^"]*)">([^<]+)</a>',
        r'<a href="\1" target="_blank" style="color:#4F7CAC;text-decoration:none;'
        r'font-family:Consolas,Menlo,monospace;font-size:11px;font-weight:500;'
        r'border-bottom:1px dotted #94A3B8;margin:0 2px;white-space:nowrap;">&#9656;\2</a>',
        out,
    )
    out = re.sub(
        r'<a href="([^"]+)">',
        r'<a href="\1" target="_blank" style="color:#1B5E9E;text-decoration:underline;word-break:break-all;">',
        out,
    )
    return out


def _build_frame_card_html(frame: dict[str, Any], caption: str, bundle: ContentBundle, *, img_src: str) -> str:
    sec = int(frame.get("seconds") or 0)
    ts = str(frame.get("timestamp") or format_timestamp(sec))
    jump_url = bundle.timestamp_url(sec)
    cap_text = caption.strip() or f"关键画面节点 ({ts})"
    return (
        '<table width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:14px 0 16px 0;background:#F1F5F9;border:1px solid #CBD5E1;border-radius:10px;">'
        '<tr><td style="padding:10px;">'
        f'<a href="{_esc(jump_url)}" target="_blank" style="text-decoration:none;">'
        f'<img src="{img_src}" alt="{_esc(cap_text)}" '
        'style="display:block;width:100%;max-width:580px;height:auto;border-radius:7px;border:1px solid #E2E8F0;" />'
        "</a>"
        '<div style="margin-top:8px;font-size:13px;line-height:1.5;color:#475467;">'
        f'<a href="{_esc(jump_url)}" target="_blank" style="display:inline-block;padding:1px 7px;margin-right:6px;'
        'background:#1B3B5A;color:#FFFFFF;border-radius:4px;text-decoration:none;'
        f'font-family:Consolas,Menlo,monospace;font-size:12px;">&#9654; {_esc(ts)}</a>'
        f"{_esc(cap_text)}"
        "</div></td></tr></table>"
    )


def _build_diagram_card_html(caption: str, *, img_src: str) -> str:
    return (
        '<table width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:14px 0 16px 0;background:#F8FAFC;border:1px solid #CBD5E1;border-radius:10px;">'
        '<tr><td style="padding:8px;">'
        f'<img src="{img_src}" alt="{_esc(caption)}" '
        'style="display:block;width:100%;max-width:580px;height:auto;border-radius:7px;border:0;" />'
        "</td></tr></table>"
    )


def ensure_section_visuals(markdown_text: str) -> str:
    """Guarantee every numbered main section (`## 一、...`) opens with a visual diagram/sectionmap."""
    import json

    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    # Split into chunks starting at each `## ` heading
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        if line.startswith("## ") and cur:
            blocks.append(cur)
            cur = [line]
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)

    out_blocks: list[str] = []
    for blk in blocks:
        header = blk[0].strip() if blk else ""
        m = _NUMBERED_H2_RE.match(header)
        body_text = "\n".join(blk[1:])
        has_visual = bool(
            _MERMAID_FENCE_RE.search(body_text)
            or _SECTIONMAP_FENCE_RE.search(body_text)
            or _CHART_FENCE_RE.search(body_text)
        )
        if m and not has_visual:
            sec_title = m.group(2).strip()
            # Extract up to 4 subheadings (`### `) or top bold bullets as outline points
            pts: list[dict[str, str]] = []
            for ln in blk[1:]:
                s = ln.strip()
                if s.startswith("### "):
                    pts.append({"head": s[4:].strip()[:16], "desc": ""})
                elif s.startswith(("- **", "* **")) and "**" in s[4:]:
                    head, _, rest = s[4:].partition("**")
                    desc = rest.lstrip("：: ").strip()[:24]
                    pts.append({"head": head.strip()[:14], "desc": desc})
                if len(pts) >= 4:
                    break
            if len(pts) >= 2:
                spec = {
                    "title": f"本节导图：{sec_title[:24]}",
                    "summary": "",
                    "points": pts[:4],
                }
                fence = "```sectionmap\n" + json.dumps(spec, ensure_ascii=False) + "\n```"
                out_blocks.append(header + "\n\n" + fence + "\n" + body_text)
                continue
        out_blocks.append("\n".join(blk))
    return "\n".join(out_blocks)


def _render_deep_body(
    deep_markdown: str,
    bundle: ContentBundle,
    *,
    diagrams_dir: Path,
    use_data_uri: bool,
    pre_rendered_diagrams: Optional[dict[str, Path]] = None,
) -> tuple[str, list[dict[str, Any]], dict[str, Path]]:
    """Render Pass 1 Markdown to styled HTML, converting Mermaid/SectionMap/Chart blocks and `{{FRAME}}` to cards."""
    cleaned_md = ensure_section_visuals(strip_duplicate_lead_header(deep_markdown))
    frame_map: dict[int, dict[str, Any]] = {}
    for kf in bundle.keyframes:
        idx = int(kf.get("index") or 0)
        p = Path(str(kf.get("path") or ""))
        if idx > 0 and p.is_file():
            frame_map[idx] = kf

    diagram_cache: dict[str, Path] = dict(pre_rendered_diagrams or {})
    inline_images: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    tokens: dict[str, str] = {}

    def _register_image(cid: str, path: Path, filename: str) -> str:
        if cid not in seen_cids:
            seen_cids.add(cid)
            inline_images.append(
                {
                    "cid": cid,
                    "path": str(path),
                    "filename": filename,
                    "mime_subtype": "png" if path.suffix.lower() == ".png" else "jpeg",
                }
            )
        return _file_data_uri(path) if use_data_uri else f"cid:{cid}"

    # 1. Expand ```mermaid blocks into 2x Retina PNG flowcharts
    mermaid_count = 0

    def _replace_mermaid(match: re.Match[str]) -> str:
        nonlocal mermaid_count
        if mermaid_count >= MAX_MERMAID_DIAGRAMS:
            return ""
        code = match.group(1).strip()
        key = f"mermaid_{mermaid_count + 1}"
        out_path = diagram_cache.get(key)
        if not out_path or not out_path.is_file():
            rendered_p = render_mermaid_flowchart(code, diagrams_dir / f"{key}.png")
            if not rendered_p:
                return ""
            out_path = rendered_p
            diagram_cache[key] = out_path
        mermaid_count += 1
        src = _register_image(f"diagram_{key}", out_path, f"{key}.png")
        marker = f"BILIDROPBLOCKTOKEN{len(tokens)}END"
        tokens[marker] = _build_diagram_card_html("逻辑流程图", img_src=src)
        return f"\n\n{marker}\n\n"

    md_step1 = _MERMAID_FENCE_RE.sub(_replace_mermaid, cleaned_md)

    # 1b. Expand ```sectionmap JSON blocks into 2x Retina chapter cover outline cards
    secmap_count = 0
    _CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

    def _detect_section_number(prefix_text: str, fallback_idx: int) -> int:
        # Look backward for the nearest numbered `## ` heading so badge matches real chapter number (e.g. 三 -> 03)
        for line in reversed(prefix_text.splitlines()):
            m = _NUMBERED_H2_RE.match(line.strip())
            if m:
                tok = m.group(1).rstrip("、.")
                if tok.isdigit():
                    return int(tok)
                if tok in _CN_NUM:
                    return _CN_NUM[tok]
                break
            if line.strip().startswith("## "):
                break
        return fallback_idx

    def _replace_sectionmap(match: re.Match[str]) -> str:
        nonlocal secmap_count
        if secmap_count >= MAX_SECTION_MAPS:
            return ""
        raw_json = match.group(1).strip()
        real_sec_num = _detect_section_number(md_step1[: match.start()], secmap_count + 1)
        key = f"sectionmap_{secmap_count + 1}"
        out_path = diagram_cache.get(key)
        if not out_path or not out_path.is_file():
            rendered_p = render_section_cover(raw_json, diagrams_dir / f"{key}.png", section_index=real_sec_num)
            if not rendered_p:
                return ""
            out_path = rendered_p
            diagram_cache[key] = out_path
        secmap_count += 1
        src = _register_image(f"diagram_{key}", out_path, f"{key}.png")
        marker = f"BILIDROPBLOCKTOKEN{len(tokens)}END"
        tokens[marker] = _build_diagram_card_html("本节导图", img_src=src)
        return f"\n\n{marker}\n\n"

    md_step1b = _SECTIONMAP_FENCE_RE.sub(_replace_sectionmap, md_step1)

    # 2. Expand ```chart JSON blocks into horizontal bar chart PNGs
    chart_count = 0

    def _replace_chart(match: re.Match[str]) -> str:
        nonlocal chart_count
        if chart_count >= MAX_CHARTS:
            return ""
        raw_json = match.group(1).strip()
        key = f"chart_{chart_count + 1}"
        out_path = diagram_cache.get(key)
        if not out_path or not out_path.is_file():
            rendered_p = render_bar_chart(raw_json, diagrams_dir / f"{key}.png")
            if not rendered_p:
                return ""
            out_path = rendered_p
            diagram_cache[key] = out_path
        chart_count += 1
        src = _register_image(f"diagram_{key}", out_path, f"{key}.png")
        marker = f"BILIDROPBLOCKTOKEN{len(tokens)}END"
        tokens[marker] = _build_diagram_card_html("数据对比图", img_src=src)
        return f"\n\n{marker}\n\n"

    md_step2 = _CHART_FENCE_RE.sub(_replace_chart, md_step1b)

    # 3. Expand {{FRAME:k|caption}} placeholders (capped at MAX_BODY_KEYFRAMES for clean pacing)
    used_frame_indices: list[int] = []

    def _replace_frame(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        caption = (match.group(2) or "").strip()
        frame = frame_map.get(idx)
        if not frame:
            return ""
        if idx not in used_frame_indices:
            if len(used_frame_indices) >= MAX_BODY_KEYFRAMES:
                return ""
            used_frame_indices.append(idx)
        src = _register_image(
            f"frame_{idx}",
            Path(frame["path"]),
            str(frame.get("filename") or f"frame_{idx}.jpg"),
        )
        marker = f"BILIDROPBLOCKTOKEN{len(tokens)}END"
        tokens[marker] = _build_frame_card_html(frame, caption, bundle, img_src=src)
        return f"\n\n{marker}\n\n"

    md_with_markers = _FRAME_PLACEHOLDER_RE.sub(_replace_frame, md_step2)
    md_linked = linkify_timestamps(md_with_markers, bundle)
    md_normalized = normalize_cjk_strong_markdown(md_linked)
    raw_html = _MD.render(md_normalized)
    styled_html = _apply_inline_email_styles(raw_html)

    for marker, card_html in tokens.items():
        styled_html = styled_html.replace(
            f'<p style="margin:0 0 11px 0;font-size:15px;line-height:1.75;color:#2C3440;">{marker}</p>',
            card_html,
        )
        styled_html = styled_html.replace(marker, card_html)

    # Fallback gallery if LLM didn't embed any frames explicitly (pick up to 3 evenly spaced)
    if not used_frame_indices and frame_map:
        all_keys = sorted(frame_map.keys())
        picks = all_keys[:3] if len(all_keys) <= 3 else [all_keys[0], all_keys[len(all_keys) // 2], all_keys[-1]]
        gallery_cards: list[str] = []
        for idx in picks:
            frame = frame_map[idx]
            src = _register_image(
                f"frame_{idx}",
                Path(frame["path"]),
                str(frame.get("filename") or f"frame_{idx}.jpg"),
            )
            gallery_cards.append(
                _build_frame_card_html(frame, f"关键画面 #{idx} ({frame.get('reason', 'scene')})", bundle, img_src=src)
            )
        styled_html += (
            '<h2 style="margin:26px 0 12px 0;padding:0 0 6px 0;font-size:17px;line-height:1.4;'
            'color:#1B3B5A;border-bottom:2px solid #DCE4EE;font-weight:700;">关键画面速览</h2>'
            + "".join(gallery_cards)
        )

    return styled_html, inline_images, diagram_cache


def _render_document(
    bundle: ContentBundle,
    brief: BriefSummary,
    deep_body_html: str,
    *,
    overview_img_src: str,
    archive_filename: str,
    report_pdf_filename: str = "",
    report_md_filename: str = "",
    share_card_filename: str = "",
    model_info: str,
    cache_hit: bool,
    repo_url: str = "",
) -> str:
    kw_html = "".join(
        f'<span style="display:inline-block;padding:2px 9px;margin:0 6px 6px 0;background:#E8EEF5;'
        f'color:#23394D;border-radius:12px;font-size:12px;font-weight:500;">#{_esc(k)}</span>'
        for k in (brief.keywords or bundle.tags[:4])
    )

    st = bundle.stats or {}
    meta_bits = [f"UP 主：{_esc(bundle.author or '未知')}"]
    if bundle.duration_sec > 0:
        meta_bits.append(f"时长：{_esc(format_timestamp(bundle.duration_sec))}")
    if bundle.published_at:
        meta_bits.append(f"发布：{_esc(bundle.published_at)}")
    if st.get("view"):
        meta_bits.append(f"播放：{_format_num(int(st['view']))}")
    meta_bits.append(f"文稿：{_esc(_transcript_badge(bundle.transcript_source))}")

    overview_map_html = (
        '<div style="margin:12px 0 10px 0;">'
        f'<img src="{overview_img_src}" alt="一图看懂：{_esc(bundle.title)}" '
        'style="display:block;width:100%;max-width:596px;height:auto;border-radius:10px;border:1px solid #CBD5E1;" />'
        "</div>"
        if overview_img_src
        else ""
    )

    takeaway_rows: list[str] = []
    for idx, item in enumerate(brief.quick_takeaways[:4], 1):
        ts_badge = ""
        if item.timestamp:
            sec = parse_timestamp_to_seconds(item.timestamp)
            ts_url = bundle.timestamp_url(sec)
            ts_badge = (
                f' <a href="{_esc(ts_url)}" target="_blank" style="color:#4F7CAC;text-decoration:none;'
                'margin-left:5px;font-family:Consolas,Menlo,monospace;font-size:11px;font-weight:500;'
                f'border-bottom:1px dotted #94A3B8;white-space:nowrap;">&#9656;{_esc(item.timestamp)}</a>'
            )
        takeaway_rows.append(
            f'<tr><td style="padding:6px 0;vertical-align:top;width:22px;font-weight:700;color:#1B3B5A;font-size:14px;">{idx}.</td>'
            f'<td style="padding:6px 0;font-size:14px;line-height:1.6;color:#1F2937;">'
            f'<strong style="color:#0F172A;">{_esc(item.title)}</strong>{ts_badge}'
            f'<div style="color:#374151;margin-top:2px;">{_esc(item.detail)}</div>'
            "</td></tr>"
        )
    takeaways_table = (
        f'<table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:8px;">'
        f"{''.join(takeaway_rows)}</table>"
        if takeaway_rows
        else ""
    )

    verdict_lines: list[str] = []
    if brief.worth_watching:
        verdict_lines.append(f"<strong>观影建议：</strong>{_esc(brief.worth_watching)}")
    if brief.audience:
        verdict_lines.append(f"<strong>适合人群：</strong>{_esc(brief.audience)}")
    verdict_html = (
        '<div style="margin-top:10px;padding:9px 12px;background:#FFFFFF;border:1px solid #D8E2EE;'
        'border-radius:8px;font-size:13px;line-height:1.6;color:#334155;">'
        + "<br/>".join(verdict_lines)
        + "</div>"
        if verdict_lines
        else ""
    )

    pitfall_html = (
        '<div style="margin-top:8px;padding:9px 12px;background:#FFF7ED;border-left:4px solid #C2410C;'
        'border-radius:6px;font-size:13px;line-height:1.58;color:#9A3412;">'
        f"<strong>&#9888; 评论区避坑 / 提醒：</strong>{_esc(brief.pitfall_alert)}</div>"
        if brief.pitfall_alert
        else ""
    )

    chapters_html = ""
    if bundle.chapters:
        ch_links = " ".join(
            f'<a href="{_esc(bundle.timestamp_url(int(c.get("start_sec") or 0)))}" target="_blank" '
            'style="display:inline-block;margin:0 6px 6px 0;padding:3px 8px;background:#F1F5F9;'
            'border:1px solid #DCE4EE;border-radius:4px;color:#1B3B5A;text-decoration:none;font-size:12px;">'
            f'<span style="font-family:Consolas,Menlo,monospace;color:#1B5E9E;">{_esc(c["timestamp"])}</span> '
            f'{_esc(c["title"])}</a>'
            for c in bundle.chapters[:20]
        )
        chapters_html = (
            '<div style="margin:14px 0 4px 0;padding:10px 12px;background:#FAFBFC;border:1px solid #E2E8F0;'
            'border-radius:8px;">'
            '<div style="font-size:12px;font-weight:700;color:#64748B;margin-bottom:6px;letter-spacing:0.5px;">'
            "进度条章节直达</div>"
            f"{ch_links}</div>"
        )

    # Subtle muted note in footer instead of jarring top yellow box in dark mode
    warnings_footer = ""
    if bundle.warnings:
        w_text = "；".join(_esc(w) for w in bundle.warnings)
        warnings_footer = f'<div style="margin-top:6px;color:#94A3B8;">采集备注：{w_text}</div>'

    part_label = f" (P{bundle.part})" if bundle.part > 1 else ""
    cache_tag = " · 命中共享缓存秒发" if cache_hit else ""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{_esc(bundle.title)} — BiliDrop 研报</title>
</head>
<body style="margin:0;padding:0;background-color:#F3F5F8;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;color:#2C3440;">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#F3F5F8;padding:14px 6px;">
  <tr>
    <td align="center">
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:640px;width:100%;table-layout:fixed;background-color:#FFFFFF;border-radius:12px;overflow:hidden;border:1px solid #CBD5E1;word-wrap:break-word;overflow-wrap:anywhere;">
        <!-- Header -->
        <tr>
          <td style="padding:20px 20px 15px 20px;background-color:#1B3B5A;color:#FFFFFF;">
            <div style="font-size:11px;letter-spacing:1.2px;text-transform:uppercase;color:#B9D0E6;margin-bottom:6px;">
              BILIDROP 哔哩投递箱 · 深度笔记研报
            </div>
            <div style="font-size:19px;line-height:1.38;font-weight:700;margin-bottom:8px;">
              <a href="{_esc(bundle.canonical_url)}" target="_blank" style="color:#FFFFFF;text-decoration:none;">
                {_esc(bundle.title)}{_esc(part_label)}
              </a>
            </div>
            <div style="font-size:12px;line-height:1.6;color:#D6E4F0;">
              {' &nbsp;·&nbsp; '.join(meta_bits)}
            </div>
          </td>
        </tr>

        <!-- Layer 1: Overview Map + 3-Minute Quick Brief -->
        <tr>
          <td style="padding:16px 18px 8px 18px;">
            {f'<div style="margin-bottom:8px;">{kw_html}</div>' if kw_html else ''}
            {overview_map_html}
            <table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#F4F8FC;border:1px solid #D3E3F5;border-radius:10px;">
              <tr>
                <td style="padding:14px 14px 12px 14px;">
                  <div style="font-size:12px;font-weight:700;color:#1B5E9E;letter-spacing:0.6px;margin-bottom:5px;">
                    &#9889; 3 分钟速览（先看这里，阅读零压力）
                  </div>
                  <div style="font-size:15px;line-height:1.55;font-weight:700;color:#0F172A;padding-bottom:8px;border-bottom:1px dashed #CBD5E1;">
                    {_esc(brief.one_liner)}
                  </div>
                  {takeaways_table}
                  {verdict_html}
                  {pitfall_html}
                </td>
              </tr>
            </table>
            {chapters_html}
          </td>
        </tr>

        <!-- Layer 2: Deep Research Report -->
        <tr>
          <td style="padding:8px 18px 18px 18px;">
            <div style="font-size:12px;font-weight:700;color:#64748B;letter-spacing:0.8px;margin:8px 0 4px 0;">
              &#128214; 深度笔记与多维拆解（正文精选有效信息，原始资料见附件）
            </div>
            {deep_body_html}
          </td>
        </tr>

        <!-- Layer 3: Deliverables, Raw Archive Notice & Compliant Footer -->
        <tr>
          <td style="padding:15px 18px 20px 18px;background:#F8FAFC;border-top:1px solid #DCE4EE;font-size:12px;line-height:1.68;color:#64748B;">
            <div style="color:#334155;font-weight:600;margin-bottom:4px;">
              &#128206; 随信独立附件清单（可直接离线阅读、归档或转发）
            </div>
            <div>
              {f"• 完整精装 PDF（连续无分页，微信/iPad/电脑直开）：<code>{_esc(report_pdf_filename)}</code><br/>" if report_pdf_filename else ""}
              {f"• 一图速览精华卡（带核心脉络，高清竖版可转发）：<code>{_esc(share_card_filename)}</code><br/>" if share_card_filename else ""}
              {f"• 纯净 Markdown 笔记（直导 Obsidian / Notion / NotebookLM）：<code>{_esc(report_md_filename)}</code><br/>" if report_md_filename else ""}
              • 原始全量归档：<code>{_esc(archive_filename)}</code>（含带时间戳逐字稿 <code>01_transcript.md</code>、全量评论与楼中楼 <code>02_comments.md</code>、全量弹幕 <code>03_danmaku.txt</code> 及元数据 <code>04_metadata.json</code>）
            </div>
            {warnings_footer}
            <div style="margin-top:10px;padding-top:8px;border-top:1px dashed #CBD5E1;color:#94A3B8;font-size:11.5px;">
              原视频直达：<a href="{_esc(bundle.canonical_url)}" target="_blank" style="color:#1B5E9E;">{_esc(bundle.canonical_url)}</a><br/>
              由 BiliDrop 自动生成 · 模型：{_esc(model_info)}{_esc(cache_tag)}
              {f' · <a href="{_esc(repo_url)}" target="_blank" style="color:#4F7CAC;">GitHub 开源项目</a>' if repo_url else ''}<br/>
              免责声明：本研报基于公开页面信息由 AI 辅助整理，仅供个人学习归档使用。
            </div>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>"""


def render_report_email(
    bundle: ContentBundle,
    brief: BriefSummary,
    deep_markdown: str,
    *,
    archive_filename: str,
    assets_dir: Optional[Path] = None,
    model_info: str = "deepseek-flash",
    cache_hit: bool = False,
    repo_url: str = "",
) -> RenderedEmail:
    """Produce CID-linked email HTML, standalone preview HTML, standalone `.md`, and 3x portrait share card."""
    base_dir = Path(assets_dir) if assets_dir else Path(tempfile.mkdtemp(prefix="bilidrop_diag_"))
    diagrams_dir = base_dir / "diagrams"
    diagrams_dir.mkdir(parents=True, exist_ok=True)

    safe_bvid = re.sub(r"[^A-Za-z0-9_-]", "_", bundle.canonical_id or "video")

    # Render top "一图看懂" overview map PNG
    overview_path = render_overview_map(bundle.title, brief, diagrams_dir / "overview_map.png")

    # Render shareable 3x portrait summary card PNG (for WeChat/Moments/Bilibili sharing)
    dur_txt = format_timestamp(bundle.duration_sec) if bundle.duration_sec > 0 else ""
    share_card_file = diagrams_dir / f"{safe_bvid}_share_card.png"
    share_card_out = render_share_card(
        bundle.title,
        brief,
        share_card_file,
        author=bundle.author,
        duration_text=dur_txt,
        repo_url=repo_url,
    )

    # Build & persist clean standalone Markdown report for Obsidian / Notion / NotebookLM
    report_md_text = build_standalone_report_markdown(
        bundle,
        brief,
        deep_markdown,
        model_info=model_info,
        repo_url=repo_url,
    )
    report_md_file = base_dir / f"{safe_bvid}_report.md"
    report_md_file.write_text(report_md_text, encoding="utf-8")

    deep_html_email, body_images, diagram_cache = _render_deep_body(
        deep_markdown,
        bundle,
        diagrams_dir=diagrams_dir,
        use_data_uri=False,
    )
    deep_html_preview, _, _ = _render_deep_body(
        deep_markdown,
        bundle,
        diagrams_dir=diagrams_dir,
        use_data_uri=True,
        pre_rendered_diagrams=diagram_cache,
    )

    inline_images: list[dict[str, Any]] = []
    overview_cid_src = ""
    overview_data_src = ""
    if overview_path and overview_path.is_file():
        inline_images.append(
            {
                "cid": "overview_map",
                "path": str(overview_path),
                "filename": "overview_map.png",
                "mime_subtype": "png",
            }
        )
        overview_cid_src = "cid:overview_map"
        overview_data_src = _file_data_uri(overview_path)

    inline_images.extend(body_images)

    share_card_name = share_card_out.name if share_card_out and share_card_out.is_file() else ""

    # First render standalone offline HTML preview, then generate continuous roll PDF from it
    html_preview_for_pdf = _render_document(
        bundle,
        brief,
        deep_html_preview,
        overview_img_src=overview_data_src,
        archive_filename=archive_filename,
        report_pdf_filename="",
        report_md_filename=report_md_file.name,
        share_card_filename=share_card_name,
        model_info=model_info,
        cache_hit=cache_hit,
        repo_url=repo_url,
    )
    report_pdf_file = base_dir / f"{safe_bvid}_report.pdf"
    report_pdf_out = render_continuous_pdf(html_preview_for_pdf, report_pdf_file)
    report_pdf_name = report_pdf_out.name if report_pdf_out and report_pdf_out.is_file() else ""

    html_email = _render_document(
        bundle,
        brief,
        deep_html_email,
        overview_img_src=overview_cid_src,
        archive_filename=archive_filename,
        report_pdf_filename=report_pdf_name,
        report_md_filename=report_md_file.name,
        share_card_filename=share_card_name,
        model_info=model_info,
        cache_hit=cache_hit,
        repo_url=repo_url,
    )
    html_preview = (
        _render_document(
            bundle,
            brief,
            deep_html_preview,
            overview_img_src=overview_data_src,
            archive_filename=archive_filename,
            report_pdf_filename=report_pdf_name,
            report_md_filename=report_md_file.name,
            share_card_filename=share_card_name,
            model_info=model_info,
            cache_hit=cache_hit,
            repo_url=repo_url,
        )
        if report_pdf_name
        else html_preview_for_pdf
    )

    short_title = bundle.title[:48] + ("…" if len(bundle.title) > 48 else "")
    subject = f"【BiliDrop】{short_title}"

    plain_lines = [
        f"【BiliDrop 深度研报】{bundle.title}",
        f"UP 主：{bundle.author} | 原链接：{bundle.canonical_url}",
        "",
        "=== 3 分钟速览 ===",
        brief.one_liner,
        "",
    ]
    for idx, t in enumerate(brief.quick_takeaways[:4], 1):
        ts = f" [{t.timestamp}]" if t.timestamp else ""
        plain_lines.append(f"{idx}. {t.title}{ts}：{t.detail}")
    if brief.pitfall_alert:
        plain_lines.append(f"\n[避坑提醒] {brief.pitfall_alert}")
    plain_lines.extend(
        [
            "",
            "=== 深度笔记研报 ===",
            strip_duplicate_lead_header(deep_markdown),
            "",
            *([f"完整精装 PDF：{report_pdf_name}"] if report_pdf_name else []),
            *([f"一图速览精华卡：{share_card_name}"] if share_card_name else []),
            f"独立 Markdown 笔记：{report_md_file.name}",
            f"原始全量资料归档：{archive_filename}",
        ]
    )

    return RenderedEmail(
        subject=subject,
        html_email=html_email,
        html_preview=html_preview,
        plain_text="\n".join(plain_lines),
        inline_images=inline_images,
        report_markdown=report_md_text,
        report_md_path=str(report_md_file),
        share_card_path=str(share_card_out) if share_card_out and share_card_out.is_file() else None,
        report_pdf_path=str(report_pdf_out) if report_pdf_out and report_pdf_out.is_file() else None,
    )
