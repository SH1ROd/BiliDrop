"""Publication-grade 3x Retina SVG -> PNG diagram engine powered by Rust `resvg-py`.

Why SVG + `resvg` instead of Pillow pixel drawing or Headless Chromium?
- Email clients (QQ Mail, Gmail, Apple Mail) strip JS and inline SVG, so CID-inlined PNG is required.
- Pure vector SVG rendered at 3x zoom (`1800px` wide) via Rust `resvg` produces razor-sharp curves,
  anti-aliased arrowheads, subtle drop-shadows, gradients, and true Regular/Bold CJK typography
  (Noto Sans CJK SC on Linux Docker / Microsoft YaHei on Windows / PingFang SC on macOS) with
  < 30 MB RAM and < 50 ms per diagram — ideal for Synology DS718+.
"""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict, deque
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import resvg_py
from PIL import ImageFont

from ..models import BriefSummary

# Logical mobile-first SVG width (matches email max-width 600px -> 1:1 readable font sizing).
# Rendered at zoom=3 by default -> 1800px crisp 3x Retina PNG!
LOGICAL_WIDTH = 600.0
DEFAULT_PNG_WIDTH = 1800

# Editorial color tokens (refined, clean inside both light & dark-mode mobile email clients)
C_CANVAS = "#F8FAFC"
C_CARD = "#FFFFFF"
C_BORDER = "#DCE4EE"
C_BORDER_STRONG = "#CBD5E1"
C_TEXT_DARK = "#0F172A"
C_TEXT_BODY = "#334155"
C_TEXT_MUTED = "#64748B"
C_NAVY = "#1B3B5A"
C_NAVY_DARK = "#122940"
C_NAVY_LIGHT = "#244D75"
C_NAVY_SOFT = "#EEF4FA"
C_ARROW = "#64748B"
C_TRACK = "#E9EFF6"

# (accent, soft_bg, gradient_end)
PILLAR_PALETTE: list[tuple[str, str, str]] = [
    ("#1B3B5A", "#EEF4FA", "#2B5A87"),  # Editorial Navy
    ("#0F766E", "#ECFAF7", "#14998F"),  # Deep Teal
    ("#B84A39", "#FDF2F0", "#D1604E"),  # Terracotta
    ("#5B5288", "#F4F2FC", "#766BA8"),  # Indigo Slate
]

_FONT_PROFILES: list[tuple[str, list[str], list[str]]] = [
    # (CSS font-family name, regular_paths, bold_paths)
    (
        "Noto Sans CJK SC",
        [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        ],
        [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
        ],
    ),
    (
        "Microsoft YaHei",
        ["C:/Windows/Fonts/msyh.ttc"],
        ["C:/Windows/Fonts/msyhbd.ttc"],
    ),
    (
        "PingFang SC",
        ["/System/Library/Fonts/PingFang.ttc"],
        ["/System/Library/Fonts/PingFang.ttc"],
    ),
    (
        "WenQuanYi Zen Hei",
        ["/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"],
        ["/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"],
    ),
]


@lru_cache(maxsize=1)
def _resolve_font_environment() -> tuple[str, tuple[str, ...], Optional[str], Optional[str]]:
    """Return `(primary_family, resvg_font_files, measure_regular_path, measure_bold_path)`."""
    for family, reg_candidates, bold_candidates in _FONT_PROFILES:
        reg_path = next((p for p in reg_candidates if Path(p).is_file()), None)
        bold_path = next((p for p in bold_candidates if Path(p).is_file()), None)
        if reg_path or bold_path:
            files: list[str] = []
            if reg_path:
                files.append(reg_path)
            if bold_path and bold_path != reg_path:
                files.append(bold_path)
            return family, tuple(files), reg_path or bold_path, bold_path or reg_path
    return "sans-serif", (), None, None


@lru_cache(maxsize=64)
def _measure_font(size_px: int, bold: bool) -> Optional[ImageFont.FreeTypeFont]:
    _, _, reg_path, bold_path = _resolve_font_environment()
    path = bold_path if bold else reg_path
    if not path:
        return None
    try:
        return ImageFont.truetype(path, size=max(8, int(round(size_px))))
    except Exception:
        return None


def _measure_text(text: str, size: float, *, bold: bool = False) -> float:
    """Estimate SVG horizontal advance width in logical px using matching TrueType metrics."""
    s = str(text or "")
    if not s:
        return 0.0
    font = _measure_font(int(round(size * 2)), bold)
    if font is not None:
        try:
            # Measure at 2x size then divide by 2 + 2.5% kerning cushion for resvg
            return (float(font.getlength(s)) / 2.0) * 1.025
        except Exception:
            pass
    # Fallback CJK/ASCII metric estimate
    w = 0.0
    for ch in s:
        w += size * (1.02 if ord(ch) > 127 else 0.58)
    return w * (1.04 if bold else 1.0)


def _wrap_text(
    text: str,
    size: float,
    max_width: float,
    *,
    bold: bool = False,
    max_lines: int = 6,
) -> list[str]:
    """CJK + ASCII-word-aware pixel-accurate line wrapper (never splits `IP`/`AI`/`GFW` mid-word)."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    token_re = re.compile(r"[A-Za-z0-9_./+:-]+|\s+|.")
    lines: list[str] = []
    for para in raw.split("\n"):
        para = para.strip()
        if not para:
            continue
        cur = ""
        for tok in token_re.findall(para):
            if not cur and tok.isspace():
                continue
            cand = cur + tok
            if _measure_text(cand, size, bold=bold) <= max_width:
                cur = cand
                continue
            if cur:
                # Avoid starting a new line with lone CJK/ASCII closing punctuation (`。`, `，`, `！`, etc.)
                if tok in "。，、；：！？）】》”’.,;:!?)":
                    lines.append((cur + tok).rstrip())
                    cur = ""
                    continue
                lines.append(cur.rstrip())
                cur = ""
                if tok.isspace():
                    continue
            if _measure_text(tok, size, bold=bold) <= max_width:
                cur = tok
            else:
                piece = ""
                for ch in tok:
                    if piece and _measure_text(piece + ch, size, bold=bold) > max_width:
                        lines.append(piece)
                        piece = ch
                    else:
                        piece += ch
                cur = piece
        if cur.strip():
            lines.append(cur.rstrip())

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while len(last) > 1 and _measure_text(last + "…", size, bold=bold) > max_width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _font_family_attr() -> str:
    primary, _, _, _ = _resolve_font_environment()
    if primary == "sans-serif":
        return "Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif"
    return f"{primary}, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif"


def _svg_text(
    x: float,
    y: float,
    text: str,
    *,
    size: float,
    fill: str,
    bold: bool = False,
    anchor: str = "start",
    letter_spacing: float = 0.0,
) -> str:
    weight = "700" if bold else "400"
    ls = f' letter-spacing="{letter_spacing:.2f}"' if letter_spacing else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" font-size="{size:.1f}" '
        f'font-weight="{weight}" text-anchor="{anchor}"{ls}>{_esc(text)}</text>'
    )


def _svg_multiline(
    x: float,
    y_top: float,
    lines: list[str],
    *,
    size: float,
    line_height: float,
    fill: str,
    bold: bool = False,
    anchor: str = "start",
) -> str:
    """Render wrapped lines starting at visual top `y_top` (baseline offset = 0.84 * size)."""
    parts: list[str] = []
    baseline_offset = size * 0.84
    for idx, line in enumerate(lines):
        by = y_top + baseline_offset + idx * line_height
        parts.append(_svg_text(x, by, line, size=size, fill=fill, bold=bold, anchor=anchor))
    return "\n".join(parts)


def _svg_defs(extra_defs: str = "") -> str:
    return f"""<defs>
  <linearGradient id="navyGrad" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" stop-color="{C_NAVY_DARK}"/>
    <stop offset="55%" stop-color="{C_NAVY}"/>
    <stop offset="100%" stop-color="{C_NAVY_LIGHT}"/>
  </linearGradient>
  <filter id="cardShadow" x="-4%" y="-6%" width="108%" height="118%">
    <feDropShadow dx="0" dy="2" stdDeviation="3.2" flood-color="#0F172A" flood-opacity="0.06"/>
  </filter>
  <filter id="nodeShadow" x="-6%" y="-10%" width="112%" height="126%">
    <feDropShadow dx="0" dy="2" stdDeviation="2.6" flood-color="#0F172A" flood-opacity="0.07"/>
  </filter>
  {extra_defs}
</defs>"""


def _render_svg_to_png(svg_body: str, logical_w: float, logical_h: float, out_path: Path, *, target_width: int = DEFAULT_PNG_WIDTH) -> Path:
    """Rasterize SVG cleanly via Rust `resvg-py` at 3x Retina scale."""
    primary, font_files, _, _ = _resolve_font_environment()
    fam_css = _font_family_attr()
    w_int = int(round(logical_w))
    h_int = int(round(logical_h))
    zoom = max(1.0, float(target_width) / float(max(1, w_int)))

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w_int}" height="{h_int}" '
        f'viewBox="0 0 {w_int} {h_int}" font-family="{_esc(fam_css)}">\n'
        f"{svg_body}\n"
        "</svg>"
    )

    kwargs: dict[str, Any] = {
        "svg_string": svg,
        "zoom": zoom,
        "shape_rendering": "geometric_precision",
        "text_rendering": "optimize_legibility",
    }
    if font_files:
        kwargs["font_files"] = list(font_files)
    if primary != "sans-serif":
        kwargs["font_family"] = primary
        kwargs["sans_serif_family"] = primary

    png_bytes = resvg_py.svg_to_bytes(**kwargs)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png_bytes)
    return out_path


# ---------------------------------------------------------------------------
# 1. Layer 1 Overview Map ("一图看懂 · 视频核心脉络总览")
# ---------------------------------------------------------------------------

def render_overview_map(
    title: str,
    brief: BriefSummary,
    out_path: Path,
    *,
    width: int = DEFAULT_PNG_WIDTH,
) -> Optional[Path]:
    """Render a crisp 3x Retina '一图看懂' executive visual summary card."""
    w = LOGICAL_WIDTH
    pad = 18.0
    inner_w = w - pad * 2

    # Build branches from explicit overview_branches or fall back to quick_takeaways
    branches: list[dict[str, Any]] = []
    for br in (brief.overview_branches or [])[:4]:
        if isinstance(br, dict) and br.get("label") and br.get("items"):
            branches.append(
                {
                    "label": str(br["label"]).strip(),
                    "items": [str(x).strip() for x in br["items"][:3] if str(x).strip()],
                }
            )
    if not branches and brief.quick_takeaways:
        for tk in brief.quick_takeaways[:4]:
            branches.append({"label": tk.title or "核心要点", "items": [tk.detail] if tk.detail else []})
    if not branches:
        branches = [{"label": "深度研报", "items": [brief.one_liner or title]}]

    # Typography sizing (1:1 mobile CSS px scale!)
    title_sz = 18.5
    title_lh = 26.0
    one_sz = 14.8
    one_lh = 22.0
    br_hdr_sz = 13.8
    br_item_sz = 12.6
    br_item_lh = 18.8
    foot_sz = 12.6
    foot_lh = 18.8

    # Measure header block
    title_lines = _wrap_text(title or "视频深度研报总览", title_sz, inner_w - 28, bold=True, max_lines=2)
    header_h = 16 + 18 + 8 + len(title_lines) * title_lh + 16

    # Measure core conclusion card
    one_text = brief.one_liner or f"《{title}》核心脉络总览"
    one_lines = _wrap_text(one_text, one_sz, inner_w - 34, bold=True, max_lines=3)
    core_h = 14 + 17 + 6 + len(one_lines) * one_lh + 14

    # Measure branch cards (2-column grid for 2/3/4 branches, 1-column if 1)
    cols = 1 if len(branches) == 1 else 2
    col_gap = 12.0
    card_w = (inner_w - col_gap * (cols - 1)) / cols

    branch_layouts: list[dict[str, Any]] = []
    for br in branches:
        wrapped_items: list[list[str]] = []
        items_h = 0.0
        for it in br["items"][:3]:
            ls = _wrap_text(it, br_item_sz, card_w - 32, bold=False, max_lines=2)
            wrapped_items.append(ls)
            items_h += len(ls) * br_item_lh + 5.5
        hdr_h = 34.0
        card_h = hdr_h + 10.0 + max(items_h, 24.0) + 6.0
        branch_layouts.append(
            {"label": br["label"], "wrapped_items": wrapped_items, "hdr_h": hdr_h, "card_h": card_h}
        )

    rows: list[list[int]] = []
    for i in range(0, len(branch_layouts), cols):
        rows.append(list(range(i, min(i + cols, len(branch_layouts)))))
    row_heights = [max(branch_layouts[idx]["card_h"] for idx in r) for r in rows]

    # Bottom footer (pitfall alert preferred, else worth_watching)
    footer_is_alert = bool(brief.pitfall_alert)
    footer_prefix = "避坑提醒：" if footer_is_alert else "观影建议："
    footer_body = (brief.pitfall_alert or brief.worth_watching or "").strip()
    footer_lines = (
        _wrap_text(f"{footer_prefix}{footer_body}", foot_sz, inner_w - 32, bold=False, max_lines=3)
        if footer_body
        else []
    )
    footer_h = (12 + len(footer_lines) * foot_lh + 12) if footer_lines else 0.0

    # Compute exact canvas height
    conn_h = 22.0
    total_h = (
        header_h
        + 14
        + core_h
        + conn_h
        + sum(row_heights)
        + max(0, len(row_heights) - 1) * 12
        + (14 + footer_h if footer_h else 0)
        + 16
    )

    parts: list[str] = [_svg_defs()]

    # Outer canvas card with clean border
    parts.append(
        f'<rect x="1" y="1" width="{w - 2:.1f}" height="{total_h - 2:.1f}" rx="14" '
        f'fill="{C_CANVAS}" stroke="{C_BORDER_STRONG}" stroke-width="1.2"/>'
    )

    # Top Navy gradient header (clipped to top corners via path)
    r_top = 13.0
    parts.append(
        f'<path d="M 1.6,{r_top:.1f} Q 1.6,1.6 {r_top:.1f},1.6 L {w - r_top:.1f},1.6 '
        f'Q {w - 1.6:.1f},1.6 {w - 1.6:.1f},{r_top:.1f} L {w - 1.6:.1f},{header_h:.1f} '
        f'L 1.6,{header_h:.1f} Z" fill="url(#navyGrad)"/>'
    )
    # Subtle eyebrow pill
    parts.append(
        f'<rect x="{pad:.1f}" y="14" width="152" height="20" rx="10" fill="#FFFFFF" fill-opacity="0.14"/>'
    )
    parts.append(
        _svg_text(pad + 10, 28.0, "一图看懂 · 核心脉络总览", size=11.0, fill="#DBEAFE", bold=True, letter_spacing=0.4)
    )
    parts.append(
        _svg_multiline(pad, 42.0, title_lines, size=title_sz, line_height=title_lh, fill="#FFFFFF", bold=True)
    )

    # Core Conclusion floating card
    cy = header_h + 14.0
    parts.append(
        f'<rect x="{pad:.1f}" y="{cy:.1f}" width="{inner_w:.1f}" height="{core_h:.1f}" rx="11" '
        f'fill="{C_CARD}" stroke="#CBD5E1" stroke-width="1" filter="url(#cardShadow)"/>'
    )
    # Left accent stripe inside conclusion card
    parts.append(
        f'<rect x="{pad + 1:.1f}" y="{cy + 10:.1f}" width="4" height="{core_h - 20:.1f}" rx="2" fill="{C_NAVY}"/>'
    )
    parts.append(_svg_text(pad + 16, cy + 25.0, "核心结论", size=11.5, fill=C_NAVY, bold=True, letter_spacing=0.5))
    parts.append(
        _svg_multiline(pad + 16, cy + 34.0, one_lines, size=one_sz, line_height=one_lh, fill=C_TEXT_DARK, bold=True)
    )

    # Connector tree from conclusion card to pillar cards
    y_conn_top = cy + core_h
    y_cards_top = y_conn_top + conn_h
    mid_x = w / 2.0
    y_mid = y_conn_top + 10.0

    def _down_arrow(ax: float, ay_tip: float, color: str = C_NAVY) -> str:
        return (
            f'<polygon points="{ax:.1f},{ay_tip:.1f} {ax - 4.2:.1f},{ay_tip - 6.5:.1f} '
            f'{ax + 4.2:.1f},{ay_tip - 6.5:.1f}" fill="{color}"/>'
        )

    if cols == 1:
        parts.append(
            f'<line x1="{mid_x:.1f}" y1="{y_conn_top:.1f}" x2="{mid_x:.1f}" y2="{y_cards_top - 5:.1f}" '
            f'stroke="{C_NAVY}" stroke-width="1.6"/>'
        )
        parts.append(_down_arrow(mid_x, y_cards_top - 1))
    else:
        left_cx = pad + card_w / 2.0
        right_cx = pad + card_w + col_gap + card_w / 2.0
        parts.append(
            f'<path d="M {mid_x:.1f},{y_conn_top:.1f} L {mid_x:.1f},{y_mid:.1f} '
            f'M {left_cx:.1f},{y_cards_top - 5:.1f} L {left_cx:.1f},{y_mid + 5:.1f} '
            f'Q {left_cx:.1f},{y_mid:.1f} {left_cx + 5:.1f},{y_mid:.1f} '
            f'L {right_cx - 5:.1f},{y_mid:.1f} '
            f'Q {right_cx:.1f},{y_mid:.1f} {right_cx:.1f},{y_mid + 5:.1f} '
            f'L {right_cx:.1f},{y_cards_top - 5:.1f}" fill="none" stroke="{C_NAVY}" stroke-width="1.6"/>'
        )
        parts.append(_down_arrow(left_cx, y_cards_top - 1))
        parts.append(_down_arrow(right_cx, y_cards_top - 1))

    # Pillar cards
    cur_y = y_cards_top
    for row_idx, r_indices in enumerate(rows):
        rh = row_heights[row_idx]
        # If odd last card in 2-col layout (3 branches), span full width cleanly!
        is_full_span = cols == 2 and len(r_indices) == 1
        for pos, b_idx in enumerate(r_indices):
            bl = branch_layouts[b_idx]
            accent, soft_bg, _ = PILLAR_PALETTE[b_idx % len(PILLAR_PALETTE)]
            cx = pad if is_full_span else (pad + pos * (card_w + col_gap))
            cw = inner_w if is_full_span else card_w
            hh = bl["hdr_h"]

            parts.append(
                f'<rect x="{cx:.1f}" y="{cur_y:.1f}" width="{cw:.1f}" height="{rh:.1f}" rx="10" '
                f'fill="{C_CARD}" stroke="{C_BORDER}" stroke-width="1" filter="url(#cardShadow)"/>'
            )
            # Soft colored top band
            r_c = 10.0
            parts.append(
                f'<path d="M {cx + 0.6:.1f},{cur_y + r_c:.1f} Q {cx + 0.6:.1f},{cur_y + 0.6:.1f} '
                f'{cx + r_c:.1f},{cur_y + 0.6:.1f} L {cx + cw - r_c:.1f},{cur_y + 0.6:.1f} '
                f'Q {cx + cw - 0.6:.1f},{cur_y + 0.6:.1f} {cx + cw - 0.6:.1f},{cur_y + r_c:.1f} '
                f'L {cx + cw - 0.6:.1f},{cur_y + hh:.1f} L {cx + 0.6:.1f},{cur_y + hh:.1f} Z" fill="{soft_bg}"/>'
            )
            # Number badge circle
            bx = cx + 18.0
            by = cur_y + hh / 2.0
            parts.append(f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="9.5" fill="{accent}"/>')
            parts.append(_svg_text(bx, by + 4.0, str(b_idx + 1), size=11.0, fill="#FFFFFF", bold=True, anchor="middle"))
            # Branch label
            label_txt = bl["label"]
            if _measure_text(label_txt, br_hdr_sz, bold=True) > cw - 44:
                label_txt = _wrap_text(label_txt, br_hdr_sz, cw - 44, bold=True, max_lines=1)[0]
            parts.append(_svg_text(cx + 34.0, by + 5.0, label_txt, size=br_hdr_sz, fill=accent, bold=True))

            # Bullet items (clean Regular weight!)
            iy = cur_y + hh + 10.0
            for ls in bl["wrapped_items"]:
                if is_full_span:
                    # Re-wrap wider if spanning full width
                    joined = "".join(ls)
                    ls = _wrap_text(joined, br_item_sz, cw - 34, bold=False, max_lines=2)
                parts.append(f'<circle cx="{cx + 14.5:.1f}" cy="{iy + br_item_sz * 0.50:.1f}" r="2.6" fill="{accent}"/>')
                parts.append(
                    _svg_multiline(cx + 24.0, iy, ls, size=br_item_sz, line_height=br_item_lh, fill=C_TEXT_BODY, bold=False)
                )
                iy += len(ls) * br_item_lh + 5.5
        cur_y += rh + 12.0

    # Bottom footer (Regular weight body text + bold prefix tag so it NEVER looks smudged!)
    if footer_lines:
        fy = cur_y + 2.0
        f_bg = "#FFF7ED" if footer_is_alert else "#F1F5F9"
        f_bd = "#FDBA74" if footer_is_alert else C_BORDER_STRONG
        f_tx = "#9A3412" if footer_is_alert else C_TEXT_BODY
        f_bar = "#EA580C" if footer_is_alert else C_NAVY
        parts.append(
            f'<rect x="{pad:.1f}" y="{fy:.1f}" width="{inner_w:.1f}" height="{footer_h:.1f}" rx="9" '
            f'fill="{f_bg}" stroke="{f_bd}" stroke-width="1"/>'
        )
        parts.append(
            f'<rect x="{pad + 1:.1f}" y="{fy + 8:.1f}" width="3.5" height="{footer_h - 16:.1f}" rx="1.8" fill="{f_bar}"/>'
        )
        # Render first line with bold prefix + regular remainder; remaining lines in clean regular!
        for idx, line in enumerate(footer_lines):
            by = fy + 12.0 + foot_sz * 0.84 + idx * foot_lh
            if idx == 0 and line.startswith(footer_prefix):
                rest = line[len(footer_prefix) :]
                parts.append(
                    f'<text x="{pad + 14:.1f}" y="{by:.1f}" fill="{f_tx}" font-size="{foot_sz:.1f}">'
                    f'<tspan font-weight="700">{_esc(footer_prefix)}</tspan>'
                    f'<tspan font-weight="400">{_esc(rest)}</tspan></text>'
                )
            else:
                parts.append(_svg_text(pad + 14, by, line, size=foot_sz, fill=f_tx, bold=False))

    return _render_svg_to_png("\n".join(parts), w, total_h, out_path, target_width=width)


# ---------------------------------------------------------------------------
# 2. Section Cover Card (`sectionmap` JSON -> Mobile-first crisp vector banner)
# ---------------------------------------------------------------------------

def render_section_cover(
    raw_json_or_dict: str | dict[str, Any],
    out_path: Path,
    *,
    width: int = DEFAULT_PNG_WIDTH,
    section_index: int = 1,
) -> Optional[Path]:
    """Render a mobile-first chapter preview card (`sectionmap`) with crisp large typography."""
    try:
        spec = json.loads(raw_json_or_dict) if isinstance(raw_json_or_dict, str) else dict(raw_json_or_dict)
    except Exception:
        return None
    if not isinstance(spec, dict):
        return None

    title = str(spec.get("title") or "本节导图").strip()
    summary = str(spec.get("summary") or "").strip()
    raw_points = spec.get("points") or []
    points: list[tuple[str, str]] = []
    for item in raw_points[:4]:
        if isinstance(item, dict):
            hd = str(item.get("head") or item.get("title") or "").strip()
            ds = str(item.get("desc") or item.get("detail") or "").strip()
            if hd:
                points.append((hd, ds))
        elif isinstance(item, str) and item.strip():
            points.append((item.strip(), ""))
    if not points and not summary:
        return None

    accent, soft_bg, _ = PILLAR_PALETTE[(max(1, section_index) - 1) % len(PILLAR_PALETTE)]
    w = LOGICAL_WIDTH
    pad = 16.0
    inner_w = w - pad * 2

    title_sz = 16.0
    title_lh = 22.5
    sum_sz = 13.0
    sum_lh = 19.0
    hd_sz = 13.8
    hd_lh = 19.5
    ds_sz = 12.6
    ds_lh = 18.5

    badge_w = 34.0
    title_lines = _wrap_text(title, title_sz, inner_w - badge_w - 14, bold=True, max_lines=2)
    sum_lines = _wrap_text(summary, sum_sz, inner_w - 4, bold=False, max_lines=2) if summary else []

    hdr_h = 14.0 + max(24.0, len(title_lines) * title_lh) + (6.0 + len(sum_lines) * sum_lh if sum_lines else 0.0) + 12.0

    # Mobile-first adaptive layout:
    # - 2 or 4 points: spacious 2-column grid (278px per card — big readable text!)
    # - 1 or 3 points: clean stacked horizontal editorial rows (full 568px width — HUGE legibility on phone!)
    use_stacked = len(points) in (1, 3)

    body_blocks: list[dict[str, Any]] = []
    body_h = 0.0
    if points:
        if use_stacked:
            row_gap = 9.0
            for idx, (hd, ds) in enumerate(points):
                txt_w = inner_w - 52.0
                hd_ls = _wrap_text(hd, hd_sz, txt_w, bold=True, max_lines=1)
                ds_ls = _wrap_text(ds, ds_sz, txt_w, bold=False, max_lines=2) if ds else []
                ch = 11.0 + len(hd_ls) * hd_lh + (3.0 + len(ds_ls) * ds_lh if ds_ls else 0.0) + 10.0
                body_blocks.append({"idx": idx, "hd_ls": hd_ls, "ds_ls": ds_ls, "h": max(46.0, ch)})
            body_h = sum(b["h"] for b in body_blocks) + row_gap * max(0, len(body_blocks) - 1)
        else:
            col_gap = 10.0
            card_w = (inner_w - col_gap) / 2.0
            for idx, (hd, ds) in enumerate(points):
                hd_ls = _wrap_text(hd, hd_sz, card_w - 46.0, bold=True, max_lines=2)
                ds_ls = _wrap_text(ds, ds_sz, card_w - 24.0, bold=False, max_lines=3) if ds else []
                ch = 12.0 + max(22.0, len(hd_ls) * hd_lh) + (5.0 + len(ds_ls) * ds_lh if ds_ls else 0.0) + 11.0
                body_blocks.append({"idx": idx, "hd_ls": hd_ls, "ds_ls": ds_ls, "h": ch, "w": card_w})
            # Group into 2-col rows
            row_h_list: list[float] = []
            for r in range(0, len(body_blocks), 2):
                rh = max(b["h"] for b in body_blocks[r : r + 2])
                row_h_list.append(rh)
                for b in body_blocks[r : r + 2]:
                    b["row_h"] = rh
                    b["row_idx"] = r // 2
            body_h = sum(row_h_list) + 10.0 * max(0, len(row_h_list) - 1)

    total_h = hdr_h + (12.0 + body_h + 14.0 if points else 4.0)

    parts: list[str] = [_svg_defs()]
    # Outer framed card
    parts.append(
        f'<rect x="1" y="1" width="{w - 2:.1f}" height="{total_h - 2:.1f}" rx="12" '
        f'fill="{C_CANVAS}" stroke="{accent}" stroke-width="1.3"/>'
    )
    # Soft tinted header band
    r_top = 11.2
    parts.append(
        f'<path d="M 1.6,{r_top:.1f} Q 1.6,1.6 {r_top:.1f},1.6 L {w - r_top:.1f},1.6 '
        f'Q {w - 1.6:.1f},1.6 {w - 1.6:.1f},{r_top:.1f} L {w - 1.6:.1f},{hdr_h:.1f} '
        f'L 1.6,{hdr_h:.1f} Z" fill="{soft_bg}"/>'
    )
    if points:
        parts.append(f'<line x1="1.6" y1="{hdr_h:.1f}" x2="{w - 1.6:.1f}" y2="{hdr_h:.1f}" stroke="{C_BORDER}" stroke-width="1"/>')

    # Chapter number pill badge
    parts.append(f'<rect x="{pad:.1f}" y="14" width="{badge_w:.1f}" height="22" rx="6" fill="{accent}"/>')
    parts.append(
        _svg_text(pad + badge_w / 2.0, 29.0, f"{section_index:02d}", size=11.5, fill="#FFFFFF", bold=True, anchor="middle")
    )
    parts.append(
        _svg_multiline(pad + badge_w + 10.0, 14.0, title_lines, size=title_sz, line_height=title_lh, fill=accent, bold=True)
    )
    if sum_lines:
        sy = 14.0 + max(24.0, len(title_lines) * title_lh) + 6.0
        parts.append(_svg_multiline(pad, sy, sum_lines, size=sum_sz, line_height=sum_lh, fill=C_TEXT_BODY, bold=False))

    # Render points
    if points:
        cur_y = hdr_h + 12.0
        if use_stacked:
            for b in body_blocks:
                bh = b["h"]
                parts.append(
                    f'<rect x="{pad:.1f}" y="{cur_y:.1f}" width="{inner_w:.1f}" height="{bh:.1f}" rx="9" '
                    f'fill="{C_CARD}" stroke="{C_BORDER}" stroke-width="1" filter="url(#cardShadow)"/>'
                )
                # Left numbered circle
                cx = pad + 21.0
                cy = cur_y + bh / 2.0
                parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="11" fill="{soft_bg}" stroke="{accent}" stroke-width="1.2"/>')
                parts.append(_svg_text(cx, cy + 4.2, str(b["idx"] + 1), size=11.5, fill=accent, bold=True, anchor="middle"))
                ty = cur_y + 11.0
                parts.append(_svg_multiline(pad + 42.0, ty, b["hd_ls"], size=hd_sz, line_height=hd_lh, fill=C_TEXT_DARK, bold=True))
                if b["ds_ls"]:
                    dy = ty + len(b["hd_ls"]) * hd_lh + 2.5
                    parts.append(_svg_multiline(pad + 42.0, dy, b["ds_ls"], size=ds_sz, line_height=ds_lh, fill=C_TEXT_MUTED, bold=False))
                cur_y += bh + 9.0
        else:
            col_gap = 10.0
            for r in range(0, len(body_blocks), 2):
                row_items = body_blocks[r : r + 2]
                rh = row_items[0]["row_h"]
                for col_i, b in enumerate(row_items):
                    cw = b["w"]
                    cx = pad + col_i * (cw + col_gap)
                    parts.append(
                        f'<rect x="{cx:.1f}" y="{cur_y:.1f}" width="{cw:.1f}" height="{rh:.1f}" rx="9" '
                        f'fill="{C_CARD}" stroke="{C_BORDER}" stroke-width="1" filter="url(#cardShadow)"/>'
                    )
                    ncx = cx + 19.0
                    ncy = cur_y + 22.0
                    parts.append(f'<circle cx="{ncx:.1f}" cy="{ncy:.1f}" r="9.5" fill="{soft_bg}" stroke="{accent}" stroke-width="1.2"/>')
                    parts.append(_svg_text(ncx, ncy + 3.8, str(b["idx"] + 1), size=11.0, fill=accent, bold=True, anchor="middle"))
                    parts.append(
                        _svg_multiline(cx + 35.0, cur_y + 12.0, b["hd_ls"], size=hd_sz, line_height=hd_lh, fill=C_TEXT_DARK, bold=True)
                    )
                    if b["ds_ls"]:
                        dy = cur_y + 12.0 + max(22.0, len(b["hd_ls"]) * hd_lh) + 5.0
                        parts.append(
                            _svg_multiline(cx + 12.0, dy, b["ds_ls"], size=ds_sz, line_height=ds_lh, fill=C_TEXT_MUTED, bold=False)
                        )
                cur_y += rh + 10.0

    return _render_svg_to_png("\n".join(parts), w, total_h, out_path, target_width=width)


# ---------------------------------------------------------------------------
# 3. Mermaid Flowchart Parser & Pure Vector SVG Renderer
# ---------------------------------------------------------------------------

_NODE_TOKEN_RE = re.compile(
    r"^([A-Za-z0-9_\u4e00-\u9fff-]+)\s*(?:\(\[(.+?)\]\)|\(\((.+?)\)\)|\[\((.+?)\)\]|\{\{(.+?)\}\}|\{(.+?)\}|\[(.+?)\]|\((.+?)\))?$"
)

_EDGE_RE = re.compile(
    r"^\s*(.+?)\s*(?:-->|==>|-.->|---)\s*(?:\|([^|]+)\|\s*)?(.+?)\s*$"
)
_INLINE_LABEL_EDGE_RE = re.compile(
    r"^\s*(.+?)\s*--\s*([^-][^->]*?)\s*-->\s*(.+?)\s*$"
)


def _clean_node_label(raw: str) -> str:
    s = (raw or "").strip().strip('"').strip("'")
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    return s.strip()


def parse_mermaid_flowchart(code: str) -> tuple[dict[str, dict[str, str]], list[tuple[str, str, str]]]:
    """Parse Mermaid `flowchart` / `graph` definitions into `(nodes, edges)`."""
    nodes: dict[str, dict[str, str]] = {}
    edges: list[tuple[str, str, str]] = []

    def _register(token: str) -> Optional[str]:
        tok = token.strip().rstrip(";")
        if not tok:
            return None
        m = _NODE_TOKEN_RE.match(tok)
        if not m:
            nid = re.sub(r"[^A-Za-z0-9_]", "_", tok)[:24] or f"n{len(nodes)}"
            if nid not in nodes:
                nodes[nid] = {"label": _clean_node_label(tok), "shape": "rect"}
            return nid
        nid = m.group(1)
        shape = "rect"
        label = ""
        if m.group(2):
            label, shape = m.group(2), "pill"
        elif m.group(3):
            label, shape = m.group(3), "pill"
        elif m.group(4):
            label, shape = m.group(4), "rect"
        elif m.group(5) or m.group(6):
            label, shape = (m.group(5) or m.group(6)), "decision"
        elif m.group(7):
            label, shape = m.group(7), "rect"
        elif m.group(8):
            label, shape = m.group(8), "pill"

        if nid not in nodes:
            nodes[nid] = {"label": _clean_node_label(label or nid), "shape": shape}
        elif label:
            nodes[nid]["label"] = _clean_node_label(label)
            nodes[nid]["shape"] = shape
        return nid

    for raw_line in (code or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("%%"):
            continue
        low = line.lower()
        if low.startswith(("flowchart", "graph ", "subgraph", "end", "style ", "classdef ", "class ", "linkstyle ")):
            continue
        if ";" in line and not line.endswith(";"):
            sublines = [s.strip() for s in line.split(";") if s.strip()]
        else:
            sublines = [line.rstrip(";")]

        for sub in sublines:
            if not sub:
                continue
            m_in = _INLINE_LABEL_EDGE_RE.match(sub)
            if m_in:
                src_raw, elabel, dst_raw = m_in.group(1), m_in.group(2), m_in.group(3)
            else:
                m_e = _EDGE_RE.match(sub)
                if m_e:
                    src_raw, elabel, dst_raw = m_e.group(1), m_e.group(2) or "", m_e.group(3)
                else:
                    _register(sub)
                    continue

            srcs = [s.strip() for s in src_raw.split("&") if s.strip()]
            dsts = [d.strip() for d in dst_raw.split("&") if d.strip()]
            for s_tok in srcs:
                sid = _register(s_tok)
                for d_tok in dsts:
                    did = _register(d_tok)
                    if sid and did and sid != did:
                        edges.append((sid, did, _clean_node_label(elabel)))

    return nodes, edges


def _assign_layers(nodes: dict[str, dict[str, str]], edges: list[tuple[str, str, str]]) -> list[list[str]]:
    """Compute cycle-safe top-down topological layers (max 3 nodes per visual row for mobile clarity)."""
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {nid: 0 for nid in nodes}
    for u, v, _ in edges:
        if u in nodes and v in nodes:
            adj[u].append(v)
            indeg[v] += 1

    layer_of: dict[str, int] = {}
    q: deque[str] = deque([nid for nid, deg in indeg.items() if deg == 0])
    if not q and nodes:
        q.append(next(iter(nodes)))

    visited_order: list[str] = []
    while q:
        u = q.popleft()
        visited_order.append(u)
        lu = layer_of.get(u, 0)
        layer_of[u] = lu
        for v in adj.get(u, []):
            layer_of[v] = max(layer_of.get(v, 0), lu + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)

    for nid in nodes:
        if nid not in layer_of:
            layer_of[nid] = max(layer_of.values(), default=0) + 1

    grouped: dict[int, list[str]] = defaultdict(list)
    for nid in nodes:
        grouped[layer_of[nid]].append(nid)

    layers: list[list[str]] = []
    for k in sorted(grouped):
        row = grouped[k]
        for i in range(0, len(row), 3):
            layers.append(row[i : i + 3])
    return layers


def extract_mermaid_title(code: str) -> str:
    for raw_line in (code or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.match(r"^%%\s*title\s*[:：]\s*(.+)$", line, flags=re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def _svg_routed_arrow(x1: float, y1: float, x2: float, y2: float, *, color: str = C_ARROW) -> tuple[str, float, float]:
    """Draw a smooth rounded-corner orthogonal SVG arrow; snaps straight if |x1-x2| <= 24 (zero awkward Z-kinks)."""
    ah = 6.5
    aw = 4.2
    if y2 <= y1 + 4:
        return "", (x1 + x2) / 2.0, (y1 + y2) / 2.0

    # Snap nearly-aligned nodes to straight vertical arrow (eliminates micro Z-kinks!)
    if abs(x1 - x2) <= 24.0:
        ax = (x1 + x2) / 2.0 if abs(x1 - x2) <= 6.0 else x2
        line = f'<line x1="{ax:.1f}" y1="{y1:.1f}" x2="{ax:.1f}" y2="{y2 - ah + 1:.1f}" stroke="{color}" stroke-width="1.6"/>'
        head = (
            f'<polygon points="{ax:.1f},{y2:.1f} {ax - aw:.1f},{y2 - ah:.1f} '
            f'{ax + aw:.1f},{y2 - ah:.1f}" fill="{color}"/>'
        )
        return line + "\n" + head, ax, (y1 + y2) / 2.0

    mid_y = y1 + (y2 - y1) * 0.42
    r = min(8.0, abs(x2 - x1) / 2.2, max(2.0, (mid_y - y1) / 2.2), max(2.0, (y2 - ah - mid_y) / 2.2))
    dx = 1.0 if x2 > x1 else -1.0
    d = (
        f"M {x1:.1f},{y1:.1f} "
        f"L {x1:.1f},{mid_y - r:.1f} "
        f"Q {x1:.1f},{mid_y:.1f} {x1 + dx * r:.1f},{mid_y:.1f} "
        f"L {x2 - dx * r:.1f},{mid_y:.1f} "
        f"Q {x2:.1f},{mid_y:.1f} {x2:.1f},{mid_y + r:.1f} "
        f"L {x2:.1f},{y2 - ah + 1:.1f}"
    )
    path = f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.6"/>'
    head = (
        f'<polygon points="{x2:.1f},{y2:.1f} {x2 - aw:.1f},{y2 - ah:.1f} '
        f'{x2 + aw:.1f},{y2 - ah:.1f}" fill="{color}"/>'
    )
    # Anchor edge label cleanly on destination vertical drop leg
    label_y = mid_y + (y2 - ah - mid_y) * 0.50
    return path + "\n" + head, x2, label_y


def render_mermaid_flowchart(
    mermaid_code: str,
    out_path: Path,
    *,
    width: int = DEFAULT_PNG_WIDTH,
    title: str = "逻辑与流程结构图",
    caption: str = "",
) -> Optional[Path]:
    """Parse a Mermaid flowchart and render it as a razor-sharp 3x SVG->PNG diagram."""
    nodes, edges = parse_mermaid_flowchart(mermaid_code)
    if not nodes:
        return None

    comment_title = extract_mermaid_title(mermaid_code)
    display_title = comment_title or caption or title
    layers = _assign_layers(nodes, edges)

    w = LOGICAL_WIDTH
    pad_x = 18.0
    inner_w = w - pad_x * 2
    title_sz = 14.8
    node_sz = 13.0
    node_lh = 18.5
    edge_sz = 11.2
    edge_lh = 15.0

    # Check whether any edge between adjacent layers carries a label (needs extra vertical space)
    has_edge_labels = any(bool(lbl) for _, _, lbl in edges)
    row_gap = 58.0 if has_edge_labels else 32.0
    col_gap = 14.0

    # Measure each node box cleanly
    node_metrics: dict[str, dict[str, Any]] = {}
    for row in layers:
        n_cols = len(row)
        max_nw = min(290.0 if n_cols == 1 else 260.0, (inner_w - col_gap * (n_cols - 1)) / n_cols)
        for nid in row:
            lbl = nodes[nid]["label"]
            lines = _wrap_text(lbl, node_sz, max_nw - 26.0, bold=True, max_lines=3) or [nid]
            text_w = max(_measure_text(ln, node_sz, bold=True) for ln in lines)
            nw = min(max_nw, max(124.0, text_w + 30.0))
            nh = max(38.0, len(lines) * node_lh + 18.0)
            node_metrics[nid] = {"lines": lines, "w": nw, "h": nh, "shape": nodes[nid]["shape"]}

    # Build parent lookup for smart column alignment (prevents micro Z-kinks on 1-to-1 chains!)
    parents_of: dict[str, list[str]] = defaultdict(list)
    for u, v, _ in edges:
        if u in nodes and v in nodes:
            parents_of[v].append(u)

    # Position nodes layer by layer
    header_h = 42.0
    cur_y = header_h + 16.0
    pos: dict[str, tuple[float, float, float, float]] = {}  # nid -> (x1, y1, x2, y2)

    for layer_idx, row in enumerate(layers):
        row_h = max(node_metrics[nid]["h"] for nid in row)
        total_row_w = sum(node_metrics[nid]["w"] for nid in row) + col_gap * (len(row) - 1)
        start_x = (w - total_row_w) / 2.0

        # If a 2-node row has direct 1-to-1 parents in the previous 2-node row, align each child to its parent's x!
        aligned_cx: Optional[list[float]] = None
        if layer_idx > 0 and len(row) == len(layers[layer_idx - 1]) and len(row) > 1:
            candidate_cxs: list[float] = []
            ok = True
            for nid in row:
                ps = [p for p in parents_of.get(nid, []) if p in pos]
                if len(ps) == 1:
                    px1, _, px2, _ = pos[ps[0]]
                    candidate_cxs.append((px1 + px2) / 2.0)
                else:
                    ok = False
                    break
            if ok:
                # Verify no overlap after parent-center alignment
                boxes = [(cx - node_metrics[nid]["w"] / 2.0, cx + node_metrics[nid]["w"] / 2.0) for cx, nid in zip(candidate_cxs, row)]
                if all(boxes[i][1] + 10.0 <= boxes[i + 1][0] for i in range(len(boxes) - 1)) and boxes[0][0] >= pad_x and boxes[-1][1] <= w - pad_x:
                    aligned_cx = candidate_cxs

        cur_x = start_x
        for i, nid in enumerate(row):
            nw = node_metrics[nid]["w"]
            nh = node_metrics[nid]["h"]
            if aligned_cx is not None:
                nx1 = aligned_cx[i] - nw / 2.0
            else:
                nx1 = cur_x
            ny1 = cur_y + (row_h - nh) / 2.0
            pos[nid] = (nx1, ny1, nx1 + nw, ny1 + nh)
            cur_x += nw + col_gap
        cur_y += row_h + row_gap

    total_h = cur_y - row_gap + 20.0
    parts: list[str] = [_svg_defs()]

    # Outer card
    parts.append(
        f'<rect x="1" y="1" width="{w - 2:.1f}" height="{total_h - 2:.1f}" rx="12" '
        f'fill="{C_CANVAS}" stroke="{C_BORDER_STRONG}" stroke-width="1.2"/>'
    )
    # Header bar
    parts.append(f'<rect x="16" y="13" width="4" height="16" rx="2" fill="{C_NAVY}"/>')
    parts.append(_svg_text(27.0, 26.2, display_title, size=title_sz, fill=C_NAVY, bold=True))
    parts.append(f'<line x1="16" y1="{header_h:.1f}" x2="{w - 16:.1f}" y2="{header_h:.1f}" stroke="{C_BORDER}" stroke-width="1"/>')

    # Draw edges first, defer edge label pills to draw ON TOP of lines
    edge_label_svgs: list[str] = []
    for u, v, elabel in edges:
        if u not in pos or v not in pos:
            continue
        ux1, uy1, ux2, uy2 = pos[u]
        vx1, vy1, vx2, vy2 = pos[v]
        ucx, vcx = (ux1 + ux2) / 2.0, (vx1 + vx2) / 2.0
        if vy1 >= uy2 - 2:
            arrow_svg, lx, ly = _svg_routed_arrow(ucx, uy2, vcx, vy1)
            parts.append(arrow_svg)
        else:
            # Back-edge routed cleanly along right gutter
            gx = w - 12.0
            u_mid = (uy1 + uy2) / 2.0
            v_mid = (vy1 + vy2) / 2.0
            d = f"M {ux2:.1f},{u_mid:.1f} L {gx:.1f},{u_mid:.1f} L {gx:.1f},{v_mid:.1f} L {vx2 + 6:.1f},{v_mid:.1f}"
            parts.append(f'<path d="{d}" fill="none" stroke="{C_ARROW}" stroke-width="1.4" stroke-dasharray="4 3"/>')
            parts.append(
                f'<polygon points="{vx2:.1f},{v_mid:.1f} {vx2 + 6:.1f},{v_mid - 3.5:.1f} '
                f'{vx2 + 6:.1f},{v_mid + 3.5:.1f}" fill="{C_ARROW}"/>'
            )
            lx, ly = gx - 42.0, (u_mid + v_mid) / 2.0

        if elabel:
            # Generous adaptive pill (wraps cleanly to 2 lines instead of brutal truncation!)
            e_lines = _wrap_text(elabel, edge_sz, 165.0, bold=False, max_lines=2)
            tw = max(_measure_text(ln, edge_sz, bold=False) for ln in e_lines)
            pw = min(182.0, tw + 16.0)
            ph = len(e_lines) * edge_lh + 7.0
            px = max(pad_x, min(w - pad_x - pw, lx - pw / 2.0))
            py = ly - ph / 2.0
            edge_label_svgs.append(
                f'<rect x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}" rx="{min(10.0, ph / 2.0):.1f}" '
                f'fill="#FFFFFF" stroke="{C_BORDER_STRONG}" stroke-width="0.9"/>'
            )
            edge_label_svgs.append(
                _svg_multiline(px + pw / 2.0, py + 3.5, e_lines, size=edge_sz, line_height=edge_lh, fill=C_TEXT_BODY, bold=False, anchor="middle")
            )

    parts.extend(edge_label_svgs)

    # Draw nodes cleanly on top
    for layer_idx, row in enumerate(layers):
        accent, soft_bg, _ = PILLAR_PALETTE[layer_idx % len(PILLAR_PALETTE)]
        is_root = layer_idx == 0 and len(row) == 1
        is_last = layer_idx == len(layers) - 1 and len(layers) > 1
        for nid in row:
            x1, y1, x2, y2 = pos[nid]
            nw, nh = x2 - x1, y2 - y1
            shape = node_metrics[nid]["shape"]
            lines = node_metrics[nid]["lines"]

            if is_root:
                fill, stroke, text_col, rx = "url(#navyGrad)", C_NAVY_DARK, "#FFFFFF", 11.0
            elif shape == "decision":
                fill, stroke, text_col, rx = "#FFFBEB", "#D97706", "#92400E", 16.0
            elif is_last:
                fill, stroke, text_col, rx = soft_bg, accent, accent, 10.0
            else:
                fill, stroke, text_col, rx = C_CARD, accent, C_TEXT_DARK, (nh / 2.0 if shape == "pill" else 9.5)

            parts.append(
                f'<rect x="{x1:.1f}" y="{y1:.1f}" width="{nw:.1f}" height="{nh:.1f}" rx="{rx:.1f}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.5" filter="url(#nodeShadow)"/>'
            )
            block_h = len(lines) * node_lh
            ty = y1 + (nh - block_h) / 2.0
            parts.append(
                _svg_multiline((x1 + x2) / 2.0, ty, lines, size=node_sz, line_height=node_lh, fill=text_col, bold=True, anchor="middle")
            )

    return _render_svg_to_png("\n".join(parts), w, total_h, out_path, target_width=width)


# ---------------------------------------------------------------------------
# 4. Horizontal Bar Chart (`chart` JSON -> Crisp Data-Viz SVG->PNG)
# ---------------------------------------------------------------------------

def render_bar_chart(raw_json: str, out_path: Path, *, width: int = DEFAULT_PNG_WIDTH) -> Optional[Path]:
    """Render a ```chart JSON block into a crisp 3x Retina horizontal bar chart PNG."""
    try:
        spec = json.loads(raw_json)
    except Exception:
        return None
    if not isinstance(spec, dict):
        return None

    labels = [str(x).strip() for x in (spec.get("labels") or []) if str(x).strip()]
    raw_vals = spec.get("values") or []
    if not labels or len(labels) != len(raw_vals):
        return None
    try:
        values = [float(v) for v in raw_vals]
    except Exception:
        return None

    title = str(spec.get("title") or "关键数据对比").strip()
    unit = str(spec.get("unit") or "").strip()
    max_val = max(max(abs(v) for v in values), 1e-6)

    # Fix: never duplicate `(单位：分)` when the title already specifies the unit!
    full_title = title
    if unit and f"单位：{unit}" not in title and f"单位:{unit}" not in title and f"({unit})" not in title and f"（{unit}）" not in title:
        full_title = f"{title}（单位：{unit}）"

    w = LOGICAL_WIDTH
    pad_x = 18.0
    title_sz = 14.8
    lbl_sz = 13.0
    val_sz = 13.0

    # Adaptive left label column width
    max_lbl_px = max(_measure_text(lb[:14], lbl_sz, bold=False) for lb in labels[:8])
    label_col_w = min(175.0, max(110.0, max_lbl_px + 14.0))
    val_col_w = 56.0
    bar_x = pad_x + label_col_w
    bar_max_w = w - bar_x - val_col_w - pad_x

    header_h = 44.0
    row_h = 34.0
    bar_h = 18.0
    rows = list(zip(labels[:8], values[:8]))
    total_h = header_h + 14.0 + len(rows) * row_h + 14.0

    # Define horizontal bar gradients
    grad_defs: list[str] = []
    for idx, (c1, _, c2) in enumerate(PILLAR_PALETTE):
        grad_defs.append(
            f'<linearGradient id="barGrad{idx}" x1="0%" y1="0%" x2="100%" y2="0%">'
            f'<stop offset="0%" stop-color="{c1}"/><stop offset="100%" stop-color="{c2}"/></linearGradient>'
        )

    parts: list[str] = [_svg_defs("\n  ".join(grad_defs))]
    parts.append(
        f'<rect x="1" y="1" width="{w - 2:.1f}" height="{total_h - 2:.1f}" rx="12" '
        f'fill="{C_CANVAS}" stroke="{C_BORDER_STRONG}" stroke-width="1.2"/>'
    )
    parts.append(f'<rect x="16" y="13" width="4" height="16" rx="2" fill="{C_NAVY}"/>')
    parts.append(_svg_text(27.0, 26.2, full_title, size=title_sz, fill=C_NAVY, bold=True))
    parts.append(f'<line x1="16" y1="{header_h:.1f}" x2="{w - 16:.1f}" y2="{header_h:.1f}" stroke="{C_BORDER}" stroke-width="1"/>')

    # Subtle vertical gridlines (25% / 50% / 75% / 100%)
    grid_top = header_h + 10.0
    grid_bot = total_h - 14.0
    for frac in (0.25, 0.5, 0.75, 1.0):
        gx = bar_x + bar_max_w * frac
        parts.append(
            f'<line x1="{gx:.1f}" y1="{grid_top:.1f}" x2="{gx:.1f}" y2="{grid_bot:.1f}" '
            f'stroke="#E2E8F0" stroke-width="0.9" stroke-dasharray="3 3"/>'
        )

    cur_y = header_h + 14.0
    for idx, (lbl, val) in enumerate(rows):
        accent, _, _ = PILLAR_PALETTE[idx % len(PILLAR_PALETTE)]
        grad_id = f"barGrad{idx % len(PILLAR_PALETTE)}"
        by = cur_y + (row_h - bar_h) / 2.0

        # Left label
        short_lbl = lbl
        if _measure_text(short_lbl, lbl_sz, bold=False) > label_col_w - 10.0:
            short_lbl = _wrap_text(short_lbl, lbl_sz, label_col_w - 10.0, bold=False, max_lines=1)[0]
        parts.append(_svg_text(pad_x, cur_y + row_h / 2.0 + 4.8, short_lbl, size=lbl_sz, fill=C_TEXT_DARK, bold=False))

        # Track + filled bar
        parts.append(
            f'<rect x="{bar_x:.1f}" y="{by:.1f}" width="{bar_max_w:.1f}" height="{bar_h:.1f}" rx="6" fill="{C_TRACK}"/>'
        )
        bw = max(8.0, bar_max_w * (abs(val) / max_val))
        parts.append(
            f'<rect x="{bar_x:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bar_h:.1f}" rx="6" fill="url(#{grad_id})"/>'
        )

        # Value text
        val_txt = (f"{int(val)}" if abs(val - round(val)) < 1e-6 else f"{val:.1f}") + unit
        parts.append(
            _svg_text(bar_x + bar_max_w + 10.0, cur_y + row_h / 2.0 + 4.8, val_txt, size=val_sz, fill=accent, bold=True)
        )
        cur_y += row_h

    return _render_svg_to_png("\n".join(parts), w, total_h, out_path, target_width=width)


# ---------------------------------------------------------------------------
# 5. Shareable Mobile Portrait Summary Card (`{bvid}_share_card.png`)
# ---------------------------------------------------------------------------

def render_share_card(
    title: str,
    brief: BriefSummary,
    out_path: Path,
    *,
    author: str = "",
    duration_text: str = "",
    repo_url: str = "",
    width: int = 1080,
) -> Optional[Path]:
    """Render a 3x Retina portrait '3 分钟精装速览图卡' (1080px wide) ready for WeChat/Moments/Bilibili sharing.

    Styled in BiliDrop's Archival Cotton Paper Light + Sakura Wax + Warm Brushed Brass palette.
    Zero emojis, bespoke 1.6px vector seal, dynamic vertical layout with zero text clipping.
    """
    if not brief.one_liner and not brief.quick_takeaways:
        return None

    # Logical width 360px rendered at zoom=3 -> 1080px crisp mobile portrait PNG
    w = 360.0
    pad_x = 20.0
    inner_w = w - 2.0 * pad_x

    # Archival Cotton Paper palette
    bg_paper = "#F6F1E9"
    card_bg = "#FFFDF9"
    card_border = "#E5DDD0"
    ink_dark = "#1C1917"
    ink_body = "#44403C"
    ink_muted = "#78716C"
    sakura = "#C94A6A"
    sakura_soft = "#FDF2F5"
    sakura_border = "#F3CDD7"
    brass = "#9A671F"
    brass_soft = "#FBF6EC"
    brass_border = "#EBD7B4"
    slate = "#3B5570"
    slate_soft = "#F1F4F8"

    title_lines = _wrap_text(title or "B 站深度研报速览", 16.5, inner_w - 28.0, bold=True, max_lines=3)
    one_lines = _wrap_text(brief.one_liner or "", 12.2, inner_w - 42.0, bold=False, max_lines=5)
    pitfall_lines = (
        _wrap_text(brief.pitfall_alert, 11.2, inner_w - 40.0, bold=False, max_lines=4)
        if brief.pitfall_alert
        else []
    )

    # Extract up to 4 overview_branches for the embedded vector mindmap skeleton
    raw_branches: list[dict[str, Any]] = []
    for br in (brief.overview_branches or [])[:4]:
        if isinstance(br, dict) and br.get("label") and br.get("items"):
            items_clean = [str(x).strip() for x in (br.get("items") or [])[:3] if str(x).strip()]
            if items_clean:
                raw_branches.append({"label": str(br["label"]).strip(), "items": items_clean})

    # Harmonious archival pillar accents (Zero bright green clash: Sakura / Slate / Brass / Plum)
    branch_tones: list[tuple[str, str, str]] = [
        ("#C94A6A", "#FDF2F5", "#F3CDD7"),  # Sakura Wax
        ("#3B5570", "#F1F4F8", "#CFD9E6"),  # Archival Slate
        ("#9A671F", "#FBF6EC", "#EBD7B4"),  # Warm Brushed Brass
        ("#6B5B7B", "#F6F3FA", "#DDD4EA"),  # Muted Plum Slate
    ]
    br_cols = 1 if len(raw_branches) == 1 else 2
    br_gap = 8.0
    br_card_w = (inner_w - br_gap * (br_cols - 1)) / max(1, br_cols)
    br_layouts: list[dict[str, Any]] = []
    for idx, br in enumerate(raw_branches):
        lbl_lines = _wrap_text(br["label"], 10.6, br_card_w - 22.0, bold=True, max_lines=2)
        hdr_h = 10.0 + len(lbl_lines) * 14.2 + 6.0
        wrapped_its: list[list[str]] = []
        items_h = 0.0
        for it in br["items"][:3]:
            ls = _wrap_text(it, 9.5, br_card_w - 26.0, bold=False, max_lines=2)
            wrapped_its.append(ls)
            items_h += len(ls) * 13.5 + 4.0
        card_h = hdr_h + 7.0 + max(items_h, 16.0) + 6.0
        br_layouts.append(
            {
                "idx": idx,
                "lbl_lines": lbl_lines,
                "hdr_h": hdr_h,
                "wrapped_its": wrapped_its,
                "h": card_h,
            }
        )
    br_rows: list[list[int]] = []
    for i in range(0, len(br_layouts), br_cols):
        br_rows.append(list(range(i, min(i + br_cols, len(br_layouts)))))
    br_row_heights = [max(br_layouts[idx]["h"] for idx in r) for r in br_rows]

    takeaways = brief.quick_takeaways[:4]
    tk_layouts: list[dict[str, Any]] = []
    for idx, tk in enumerate(takeaways, 1):
        t_head = _wrap_text(tk.title or f"要点 {idx}", 12.0, inner_w - 76.0, bold=True, max_lines=2)
        t_det = _wrap_text(tk.detail or "", 10.8, inner_w - 48.0, bold=False, max_lines=4)
        item_h = 12.0 + len(t_head) * 16.5 + (4.0 + len(t_det) * 15.5 if t_det else 0.0) + 10.0
        tk_layouts.append(
            {
                "idx": idx,
                "ts": (tk.timestamp or "").strip(),
                "head": t_head,
                "det": t_det,
                "h": item_h,
            }
        )

    # Measure total vertical height precisely
    cur_y = 20.0
    # Top brand header
    header_h = 34.0
    cur_y += header_h + 10.0

    # Title card
    meta_bits = []
    if author:
        meta_bits.append(f"UP · {author}")
    if duration_text:
        meta_bits.append(f"时长 {duration_text}")
    meta_str = "   |   ".join(meta_bits) if meta_bits else "B 站五维精读研报"
    kws = [k for k in (brief.keywords or []) if k][:4]
    title_card_y = cur_y
    title_card_h = 16.0 + len(title_lines) * 23.0 + 18.0 + (24.0 if kws else 0.0) + 14.0
    cur_y += title_card_h + 12.0

    # One-liner Sakura callout
    one_card_y = cur_y
    one_card_h = (12.0 + 17.0 + len(one_lines) * 17.5 + 14.0) if one_lines else 0.0
    if one_card_h:
        cur_y += one_card_h

    # Embedded Vector Mindmap / Structure Pillars (connects directly below One-Liner!)
    br_sec_y = cur_y
    br_conn_h = 20.0 if (br_layouts and one_card_h) else (22.0 if br_layouts else 0.0)
    if br_layouts:
        cur_y += br_conn_h
        br_row_ys: list[float] = []
        for rh in br_row_heights:
            br_row_ys.append(cur_y)
            cur_y += rh + 8.0
        cur_y += 6.0
    else:
        br_row_ys = []
        if one_card_h:
            cur_y += 12.0

    # Takeaways section
    tk_sec_y = cur_y
    if tk_layouts:
        cur_y += 22.0  # section label
        for tkl in tk_layouts:
            tkl["y"] = cur_y
            cur_y += tkl["h"] + 8.0
        cur_y += 4.0

    # Optional pitfall alert
    pit_y = cur_y
    pit_h = (12.0 + 16.0 + len(pitfall_lines) * 16.0 + 12.0) if pitfall_lines else 0.0
    if pit_h:
        cur_y += pit_h + 12.0

    # Footer watermark bar
    footer_y = cur_y + 2.0
    footer_h = 46.0 if repo_url else 34.0
    total_h = footer_y + footer_h + 18.0

    parts: list[str] = [_svg_defs()]
    # Outer archival paper canvas
    parts.append(f'<rect x="0" y="0" width="{w:.1f}" height="{total_h:.1f}" fill="{bg_paper}"/>')
    parts.append(
        f'<rect x="8" y="8" width="{w - 16:.1f}" height="{total_h - 16:.1f}" rx="16" '
        f'fill="none" stroke="{card_border}" stroke-width="1"/>'
    )

    # Top brand header (bespoke Polaroid TV seal icon + archival title)
    hy = 20.0
    parts.append(
        f'<rect x="{pad_x:.1f}" y="{hy + 3:.1f}" width="26" height="26" rx="7" '
        f'fill="{sakura_soft}" stroke="{sakura_border}" stroke-width="1.2"/>'
    )
    parts.append(
        f'<g transform="translate({pad_x + 4:.1f},{hy + 7:.1f}) scale(0.5)">'
        f'<rect x="3" y="6" width="30" height="22" rx="7" fill="{card_bg}" stroke="{sakura}" stroke-width="2.4"/>'
        f'<path d="M12 3.5L15.5 6.5M24 3.5L20.5 6.5" stroke="{sakura}" stroke-width="2.4" stroke-linecap="round"/>'
        f'<rect x="8" y="11" width="20" height="9" rx="3" fill="{sakura}" fill-opacity="0.16"/>'
        f'<path d="M10 26H26L23 32H13L10 26Z" fill="{card_bg}" stroke="{sakura}" stroke-width="2" stroke-linejoin="round"/>'
        f'<circle cx="18" cy="28.5" r="2.6" fill="{sakura}"/>'
        f'</g>'
    )
    parts.append(_svg_text(pad_x + 34.0, hy + 15.5, "BILIDROP", size=11.0, fill=sakura, bold=True, letter_spacing=1.2))
    parts.append(_svg_text(pad_x + 34.0, hy + 28.0, "一图速览 · 深度研报精华卡", size=9.6, fill=ink_muted, bold=False))
    parts.append(
        f'<rect x="{w - pad_x - 74:.1f}" y="{hy + 7:.1f}" width="74" height="19" rx="9.5" '
        f'fill="{card_bg}" stroke="{card_border}" stroke-width="1"/>'
    )
    parts.append(
        _svg_text(w - pad_x - 37.0, hy + 19.8, "五维精读", size=9.4, fill=slate, bold=True, anchor="middle")
    )

    # Title card
    parts.append(
        f'<rect x="{pad_x:.1f}" y="{title_card_y:.1f}" width="{inner_w:.1f}" height="{title_card_h:.1f}" rx="12" '
        f'fill="{card_bg}" stroke="{card_border}" stroke-width="1.1" filter="url(#cardShadow)"/>'
    )
    parts.append(_svg_multiline(pad_x + 14.0, title_card_y + 15.0, title_lines, size=16.5, line_height=23.0, fill=ink_dark, bold=True))
    meta_y = title_card_y + 15.0 + len(title_lines) * 23.0 + 13.0
    parts.append(_svg_text(pad_x + 14.0, meta_y, meta_str, size=9.8, fill=ink_muted, bold=False))
    if kws:
        kx = pad_x + 14.0
        ky = meta_y + 10.0
        for kw in kws:
            label = f"#{kw[:14]}"
            kw_w = _measure_text(label, 9.2, bold=False) + 14.0
            if kx + kw_w > pad_x + inner_w - 10.0:
                break
            parts.append(
                f'<rect x="{kx:.1f}" y="{ky:.1f}" width="{kw_w:.1f}" height="18" rx="9" fill="{slate_soft}"/>'
            )
            parts.append(_svg_text(kx + 7.0, ky + 12.2, label, size=9.2, fill=slate, bold=False))
            kx += kw_w + 6.0

    # One-liner Sakura callout
    if one_card_h:
        parts.append(
            f'<rect x="{pad_x:.1f}" y="{one_card_y:.1f}" width="{inner_w:.1f}" height="{one_card_h:.1f}" rx="12" '
            f'fill="{sakura_soft}" stroke="{sakura_border}" stroke-width="1.1"/>'
        )
        parts.append(
            f'<rect x="{pad_x + 10.0:.1f}" y="{one_card_y + 12.0:.1f}" width="3.5" height="{one_card_h - 24.0:.1f}" '
            f'rx="1.8" fill="{sakura}"/>'
        )
        parts.append(_svg_text(pad_x + 22.0, one_card_y + 23.0, "一句话核心结论", size=10.2, fill=sakura, bold=True, letter_spacing=0.6))
        parts.append(
            _svg_multiline(pad_x + 22.0, one_card_y + 30.0, one_lines, size=12.2, line_height=17.5, fill=ink_dark, bold=False)
        )

    # Embedded Vector Mindmap / Structure Pillars
    if br_layouts:
        if one_card_h:
            mid_x = w / 2.0
            stem_top = br_sec_y
            stem_mid = br_sec_y + br_conn_h * 0.5
            stem_bot = br_sec_y + br_conn_h
            parts.append(f'<line x1="{mid_x:.1f}" y1="{stem_top:.1f}" x2="{mid_x:.1f}" y2="{stem_mid:.1f}" stroke="{card_border}" stroke-width="1.4"/>')
            if br_cols == 2 and len(br_rows[0]) == 2:
                lx = pad_x + br_card_w / 2.0
                rx = pad_x + br_card_w + br_gap + br_card_w / 2.0
                parts.append(
                    f'<path d="M {lx:.1f},{stem_bot:.1f} L {lx:.1f},{stem_mid + 4:.1f} Q {lx:.1f},{stem_mid:.1f} {lx + 4:.1f},{stem_mid:.1f} '
                    f'L {rx - 4:.1f},{stem_mid:.1f} Q {rx:.1f},{stem_mid:.1f} {rx:.1f},{stem_mid + 4:.1f} L {rx:.1f},{stem_bot:.1f}" '
                    f'fill="none" stroke="{card_border}" stroke-width="1.4"/>'
                )
            else:
                parts.append(f'<line x1="{mid_x:.1f}" y1="{stem_mid:.1f}" x2="{mid_x:.1f}" y2="{stem_bot:.1f}" stroke="{card_border}" stroke-width="1.4"/>')
            # Tiny centered pill label on connector rail
            parts.append(f'<rect x="{mid_x - 36:.1f}" y="{stem_mid - 7.5:.1f}" width="72" height="15" rx="7.5" fill="{bg_paper}" stroke="{card_border}" stroke-width="0.9"/>')
            parts.append(_svg_text(mid_x, stem_mid + 3.2, "核心脉络", size=8.6, fill=ink_muted, bold=True, anchor="middle"))
        else:
            parts.append(_svg_text(pad_x + 2.0, br_sec_y + 14.0, "核心脉络图谱", size=10.4, fill=ink_muted, bold=True, letter_spacing=0.8))

        for r_idx, row_indices in enumerate(br_rows):
            ry = br_row_ys[r_idx]
            rh = br_row_heights[r_idx]
            row_cols = len(row_indices)
            # If last row has 1 odd item in a 2-col layout, span full width cleanly!
            span_full = (br_cols == 2 and row_cols == 1)
            for c_pos, b_idx in enumerate(row_indices):
                bl = br_layouts[b_idx]
                acc, soft_bg, bd_col = branch_tones[b_idx % len(branch_tones)]
                cx = pad_x if span_full else (pad_x + c_pos * (br_card_w + br_gap))
                cw = inner_w if span_full else br_card_w
                parts.append(
                    f'<rect x="{cx:.1f}" y="{ry:.1f}" width="{cw:.1f}" height="{rh:.1f}" rx="10" '
                    f'fill="{card_bg}" stroke="{bd_col}" stroke-width="1.05"/>'
                )
                # Soft header band inside pillar card
                hh = bl["hdr_h"]
                parts.append(
                    f'<path d="M {cx + 1:.1f},{ry + 10:.1f} Q {cx + 1:.1f},{ry + 1:.1f} {cx + 10:.1f},{ry + 1:.1f} '
                    f'L {cx + cw - 10:.1f},{ry + 1:.1f} Q {cx + cw - 1:.1f},{ry + 1:.1f} {cx + cw - 1:.1f},{ry + 10:.1f} '
                    f'L {cx + cw - 1:.1f},{ry + hh:.1f} L {cx + 1:.1f},{ry + hh:.1f} Z" fill="{soft_bg}"/>'
                )
                parts.append(
                    f'<line x1="{cx + 1:.1f}" y1="{ry + hh:.1f}" x2="{cx + cw - 1:.1f}" y2="{ry + hh:.1f}" stroke="{bd_col}" stroke-width="0.8"/>'
                )
                # Accent bar + branch title
                parts.append(f'<rect x="{cx + 8:.1f}" y="{ry + 9:.1f}" width="2.8" height="{max(10.0, hh - 16.0):.1f}" rx="1.4" fill="{acc}"/>')
                parts.append(_svg_multiline(cx + 15.0, ry + 8.0, bl["lbl_lines"], size=10.6, line_height=14.2, fill=acc, bold=True))
                # Bullet items
                iy = ry + hh + 7.0
                for ls in bl["wrapped_its"]:
                    parts.append(f'<circle cx="{cx + 12.5:.1f}" cy="{iy + 5.2:.1f}" r="2.0" fill="{acc}" fill-opacity="0.72"/>')
                    parts.append(_svg_multiline(cx + 19.0, iy, ls, size=9.5, line_height=13.5, fill=ink_body, bold=False))
                    iy += len(ls) * 13.5 + 4.0

    # Takeaways section
    if tk_layouts:
        parts.append(_svg_text(pad_x + 2.0, tk_sec_y + 13.0, "核心要点提炼", size=10.4, fill=ink_muted, bold=True, letter_spacing=0.8))
        for tkl in tk_layouts:
            ty = tkl["y"]
            th = tkl["h"]
            parts.append(
                f'<rect x="{pad_x:.1f}" y="{ty:.1f}" width="{inner_w:.1f}" height="{th:.1f}" rx="10" '
                f'fill="{card_bg}" stroke="{card_border}" stroke-width="1"/>'
            )
            # Number badge
            parts.append(
                f'<circle cx="{pad_x + 18.0:.1f}" cy="{ty + 18.5:.1f}" r="9" fill="{slate_soft}"/>'
            )
            parts.append(
                _svg_text(pad_x + 18.0, ty + 22.0, str(tkl["idx"]), size=10.0, fill=slate, bold=True, anchor="middle")
            )
            if tkl["ts"]:
                ts_txt = tkl["ts"]
                ts_w = _measure_text(ts_txt, 9.0, bold=True) + 12.0
                parts.append(
                    f'<rect x="{pad_x + inner_w - ts_w - 10.0:.1f}" y="{ty + 10.5:.1f}" width="{ts_w:.1f}" height="16" rx="4" '
                    f'fill="{sakura_soft}" stroke="{sakura_border}" stroke-width="0.8"/>'
                )
                parts.append(
                    _svg_text(pad_x + inner_w - ts_w / 2.0 - 10.0, ty + 21.6, ts_txt, size=9.0, fill=sakura, bold=True, anchor="middle")
                )
            parts.append(
                _svg_multiline(pad_x + 34.0, ty + 11.0, tkl["head"], size=12.0, line_height=16.5, fill=ink_dark, bold=True)
            )
            if tkl["det"]:
                det_y = ty + 11.0 + len(tkl["head"]) * 16.5 + 4.0
                parts.append(
                    _svg_multiline(pad_x + 34.0, det_y, tkl["det"], size=10.8, line_height=15.5, fill=ink_body, bold=False)
                )

    # Optional pitfall alert
    if pit_h:
        parts.append(
            f'<rect x="{pad_x:.1f}" y="{pit_y:.1f}" width="{inner_w:.1f}" height="{pit_h:.1f}" rx="10" '
            f'fill="{brass_soft}" stroke="{brass_border}" stroke-width="1.1"/>'
        )
        parts.append(
            f'<rect x="{pad_x + 10.0:.1f}" y="{pit_y + 11.0:.1f}" width="3.5" height="{pit_h - 22.0:.1f}" '
            f'rx="1.8" fill="{brass}"/>'
        )
        parts.append(_svg_text(pad_x + 22.0, pit_y + 22.0, "评论区避坑与反转提醒", size=10.0, fill=brass, bold=True))
        parts.append(
            _svg_multiline(pad_x + 22.0, pit_y + 29.0, pitfall_lines, size=11.2, line_height=16.0, fill=ink_dark, bold=False)
        )

    # Bottom watermark bar
    parts.append(f'<line x1="{pad_x:.1f}" y1="{footer_y:.1f}" x2="{w - pad_x:.1f}" y2="{footer_y:.1f}" stroke="{card_border}" stroke-width="1" stroke-dasharray="3 3"/>')
    parts.append(
        _svg_text(w / 2.0, footer_y + 18.0, "由开源工具 BiliDrop 自动生成 · 字幕 / 画面 / 评论 / 弹幕五维精读", size=8.8, fill=ink_muted, bold=False, anchor="middle")
    )
    if repo_url:
        clean_repo = repo_url.replace("https://", "").replace("http://", "").rstrip("/")
        parts.append(
            _svg_text(w / 2.0, footer_y + 33.0, clean_repo, size=8.8, fill=slate, bold=True, anchor="middle")
        )
    else:
        parts.append(
            _svg_text(w / 2.0, footer_y + 31.0, "仅供个人学习归档 · 欢迎分享转发", size=8.4, fill=ink_muted, bold=False, anchor="middle")
        )

    return _render_svg_to_png("\n".join(parts), w, total_h, out_path, target_width=width)
