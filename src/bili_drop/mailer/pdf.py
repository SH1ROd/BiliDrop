"""Continuous single-page (roll) PDF renderer powered by lightweight WeasyPrint (no Chromium).

Design goals:
- Mobile & WeChat reading perfection: renders the full report onto ONE seamless continuous PDF page
  (175mm wide, exact measured height) so diagrams and keyframes are NEVER sliced across A4 page breaks.
- Preserves crisp vector CJK typography (Noto Sans CJK SC), selectable/copyable text, and clickable
  Bilibili `?t=` timestamp hyperlinks.
- Automatically falls back to smart multi-page pagination (`break-inside: avoid`) if an ultra-long
  report exceeds the PDF specification single-page ceiling (4,800 mm).
- Gracefully returns `None` if WeasyPrint/Pango runtime libraries are unavailable on a dev host.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("bili_drop.pdf")

_PX_PER_MM = 96.0 / 25.4
_PDF_STYLE_MARKER = "/* BILIDROP_PDF_OVERRIDES */"


def _inject_pdf_css(html_text: str, page_css: str) -> str:
    style_block = f"""
<style>
{_PDF_STYLE_MARKER}
{page_css}
html, body {{
  margin: 0 !important;
  padding: 0 !important;
  background: #F4F7FA !important;
  font-family: "Noto Sans CJK SC", "Microsoft YaHei", "PingFang SC", sans-serif !important;
  -webkit-print-color-adjust: exact !important;
  print-color-adjust: exact !important;
}}
table {{
  border-collapse: collapse;
}}
table[width="100%"] {{
  width: 100% !important;
  table-layout: fixed !important;
}}
td, th {{
  overflow-wrap: break-word;
  word-wrap: break-word;
}}
img {{
  max-width: 100% !important;
  height: auto !important;
}}
a {{
  text-decoration: none;
}}
</style>
"""
    if "</head>" in html_text:
        return html_text.replace("</head>", style_block + "\n</head>", 1)
    return style_block + html_text


def _measure_rendered_bottom_px(page: Any) -> float:
    """Walk WeasyPrint's rendered box tree to find the exact visual bottom Y coordinate in CSS px."""
    max_bottom = 0.0
    stack = [page._page_box]
    while stack:
        box = stack.pop()
        tag = getattr(box, "element_tag", None)
        # Skip the outer page/margin/html/body wrappers whose height equals the tall probe page
        if tag not in (None, "html", "body") and not box.__class__.__name__.endswith(("PageBox", "MarginBox")):
            py = getattr(box, "position_y", None)
            bh = getattr(box, "height", None)
            if isinstance(py, (int, float)) and isinstance(bh, (int, float)) and bh > 0:
                bot = float(py) + float(bh)
                if bot > max_bottom:
                    max_bottom = bot
        children = getattr(box, "children", None)
        if children:
            stack.extend(children)
    return max_bottom


def render_continuous_pdf(
    html_preview: str,
    out_path: Path,
    *,
    page_width_mm: float = 175.0,
    max_single_page_mm: float = 4800.0,
) -> Optional[Path]:
    """Render standalone `html_preview` into a seamless single-page continuous PDF.

    Returns `out_path` on success, or `None` if WeasyPrint / system Pango is unavailable.
    """
    if not html_preview or not html_preview.strip():
        return None
    try:
        from weasyprint import HTML  # type: ignore[import-untyped]
    except Exception as exc:
        logger.info("WeasyPrint unavailable on this host, skipping PDF generation: %s", exc)
        return None

    try:
        # Remove any outer email-client body padding and center cleanly at 100% of page width
        cleaned = re.sub(
            r'(<table[^>]*?max-width:\s*)640px',
            r'\g<1>100%',
            html_preview,
            count=2,
            flags=re.IGNORECASE,
        )

        # Pass 1: probe exact content height on a tall canvas safely below PDF's 5080mm spec ceiling
        probe_css = f"""
@page {{
  size: {page_width_mm:.1f}mm {max_single_page_mm:.1f}mm;
  margin: 0;
}}
"""
        probe_html = _inject_pdf_css(cleaned, probe_css)
        probe_doc = HTML(string=probe_html).render()

        out_path.parent.mkdir(parents=True, exist_ok=True)

        if len(probe_doc.pages) == 1:
            bottom_px = _measure_rendered_bottom_px(probe_doc.pages[0])
            if bottom_px > 40.0:
                exact_h_mm = min(max_single_page_mm, max(120.0, (bottom_px / _PX_PER_MM) + 10.0))
                final_css = f"""
@page {{
  size: {page_width_mm:.1f}mm {exact_h_mm:.1f}mm;
  margin: 0;
}}
"""
                final_html = _inject_pdf_css(cleaned, final_css)
                HTML(string=final_html).write_pdf(str(out_path))
                if out_path.is_file() and out_path.stat().st_size > 1000:
                    return out_path

        # Fallback for ultra-long (>4.8m) reports: smart multi-page with anti-slice rules
        multi_css = f"""
@page {{
  size: {page_width_mm:.1f}mm 297mm;
  margin: 8mm 6mm;
}}
img, figure, pre, blockquote {{
  break-inside: avoid !important;
  page-break-inside: avoid !important;
  max-height: 245mm !important;
}}
h1, h2, h3 {{
  break-after: avoid !important;
  page-break-after: avoid !important;
}}
"""
        multi_html = _inject_pdf_css(cleaned, multi_css)
        HTML(string=multi_html).write_pdf(str(out_path))
        return out_path if out_path.is_file() and out_path.stat().st_size > 1000 else None
    except Exception as exc:
        logger.warning("PDF rendering failed (non-fatal, email will still send): %s", exc)
        return None
