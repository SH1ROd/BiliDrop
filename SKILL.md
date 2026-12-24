---
name: bilidrop-video-research
description: Use BiliDrop CLI to extract a Bilibili video's 5-dimension context (subtitles/ASR, keyframes, high-like comments & subreplies, danmaku density peaks, metadata) and generate a structured deep research report (Markdown + offline HTML + 3-minute share card + raw archive ZIP).
---

# BiliDrop CLI Agent Skill

This skill lets AI coding assistants (Claude Code, Codex, Antigravity, etc.) invoke BiliDrop locally to turn any public Bilibili video URL or BV ID into a structured deep research note with clickable timestamps, verified facts, and a clean Markdown file ready for Obsidian / Notion.

## Prerequisites
1. Python 3.11+ and `uv` installed.
2. `.env` configured with `DEEPSEEK_API_KEY` (required for report synthesis and ASR fallback).
3. Optional: Bilibili login session configured via `/admin` QR scan for official AI subtitles and deep comment pagination.

## Usage

Run a single-video research pipeline and save all outputs (`report_preview.html`, `{bvid}_report.md`, `diagrams/{bvid}_share_card.png`, and `{bvid}_raw_archive.zip`) into a target folder:

```bash
uv run bili-drop run-once "https://www.bilibili.com/video/BV1xxxxxxxxxx" --out ./output/research_note
```

## Output Files
- `{bvid}_report.md` — Clean standalone Markdown report with YAML frontmatter, 3-minute executive summary, clickable Bilibili timestamps, and deep notes (directly readable by LLMs or importable into Obsidian/Notion).
- `report_preview.html` — Self-contained offline HTML report with embedded vector diagrams and keyframes.
- `diagrams/{bvid}_share_card.png` — High-resolution vertical 3-minute summary card.
- `{bvid}_raw_archive.zip` — Raw transcript (`01_transcript.md`), full comments & subreplies (`02_comments.md`), full danmaku (`03_danmaku.txt`), and structured metadata (`04_metadata.json`).
