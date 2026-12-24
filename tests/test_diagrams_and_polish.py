"""Offline tests for 2x PNG overview map, Mermaid flowchart rendering, bar charts, and UI polish fixes."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from bili_drop.mailer.diagrams import (
    extract_mermaid_title,
    parse_mermaid_flowchart,
    render_bar_chart,
    render_mermaid_flowchart,
    render_overview_map,
    render_section_cover,
)
from bili_drop.mailer.renderer import ensure_section_visuals, render_report_email, strip_duplicate_lead_header
from bili_drop.mailer.smtp import build_mime_message
from bili_drop.models import BriefSummary, ContentBundle, TakeawayItem


def test_overview_map_and_mermaid_and_bar_chart_render(tmp_path: Path):
    brief = BriefSummary(
        one_liner="低功耗群晖用单容器即可跑满自动研报与邮件投递。",
        worth_watching="看本研报即可，关键架构与避坑已全提炼",
        audience="群晖 NAS 与家庭自建用户",
        pitfall_alert="务必配置 mem_limit 防止 ffmpeg 吃满内存",
        quick_takeaways=[
            TakeawayItem(title="单容器轻量", detail="FastAPI+SQLite 内存 <300MB", timestamp="00:00"),
            TakeawayItem(title="自动续期", detail="B 站每日自动刷新 Cookie", timestamp="03:20"),
        ],
        keywords=["群晖NAS", "Docker", "研报"],
        overview_branches=[
            {"label": "为什么这么设计", "items": ["J3455 无独显约束", "云端 ASR 不占本地 CPU"]},
            {"label": "核心流水线", "items": ["五维数据提取", "两段式 LLM 先简后深"]},
            {"label": "阅读与归档", "items": ["一图看懂 + 3 分钟速览", "原始逐字稿打包附件"]},
        ],
    )
    ov = render_overview_map("群晖 DS718+ 家庭研报服务实战", brief, tmp_path / "ov.png")
    assert ov and ov.is_file()
    with Image.open(ov) as im:
        assert im.width == 1800 and im.height > 600

    mermaid = """
    flowchart TD
      A[手机一键分享] --> B{是否有官方字幕}
      B -->|有字幕| C[直接拉取 BCC 字幕]
      B -->|无字幕| D[静音切分 + DeepSeek ASR]
      C & D --> E[两段式研报 + 邮件投递]
    """
    nodes, edges = parse_mermaid_flowchart(mermaid)
    assert len(nodes) == 5
    assert len(edges) == 5
    assert nodes["B"]["shape"] == "decision"

    fl = render_mermaid_flowchart(mermaid, tmp_path / "flow.png", caption="处理流程")
    assert fl and fl.is_file()
    with Image.open(fl) as im:
        assert im.width == 1800 and im.height > 400

    chart = render_bar_chart(
        '{"title":"各阶段耗时占比","unit":"秒","labels":["采集","ASR转写","两段LLM"],"values":[12,68,35]}',
        tmp_path / "chart.png",
    )
    assert chart and chart.is_file()


def test_strip_duplicate_lead_header_and_zero_timestamp_pill(tmp_path: Path):
    dup_md = """# 重复的视频标题

> 链接：https://www.bilibili.com/video/BV1abc123456
> UP 主：测试UP · 播放 10万

## 一、真正正文

在 [00:00] 开场就给出结论。

```mermaid
flowchart TD
  A[起点] --> B[核心结论]
```
"""
    stripped = strip_duplicate_lead_header(dup_md)
    assert stripped.startswith("## 一、真正正文")
    assert "重复的视频标题" not in stripped

    # Create 6 dummy frames to verify MAX_BODY_KEYFRAMES=4 cap
    kfs = []
    for i in range(1, 7):
        p = tmp_path / f"f{i}.jpg"
        Image.new("RGB", (160, 90), (30 * i, 60, 90)).save(p, "JPEG")
        kfs.append({"index": i, "path": str(p), "filename": p.name, "seconds": i * 20, "timestamp": f"00:{i*20:02d}"})

    bundle = ContentBundle(
        platform="bilibili",
        canonical_id="BV1abc123456",
        canonical_url="https://www.bilibili.com/video/BV1abc123456",
        title="测试标题",
        author="测试UP",
        keyframes=kfs,
    )
    brief = BriefSummary(
        one_liner="一句话总结",
        quick_takeaways=[TakeawayItem(title="要点", detail="细节", timestamp="00:00")],
        overview_branches=[{"label": "核心", "items": ["要点A", "要点B"]}],
    )
    md_with_6_frames = dup_md + "\n" + "\n".join(f"{{{{FRAME:{i}|画面{i}}}}}" for i in range(1, 7))
    rendered = render_report_email(bundle, brief, md_with_6_frames, archive_filename="raw.zip", assets_dir=tmp_path)

    # 00:00 timestamp must carry ?t=0 and whisper-quiet inline styling (&#9656;00:00)
    assert "https://www.bilibili.com/video/BV1abc123456?t=0" in rendered.html_email
    assert "&#9656;00:00" in rendered.html_email
    # Overview map + 1 mermaid diagram + capped 4 frames = 6 inline images
    cids = [img["cid"] for img in rendered.inline_images]
    assert "overview_map" in cids
    assert "diagram_mermaid_1" in cids
    assert sum(1 for c in cids if c.startswith("frame_")) == 4

    mime = build_mime_message(from_name="B", from_email="a@qq.com", to_email="b@qq.com", rendered=rendered)
    raw = mime.as_bytes()
    assert b"Content-Type: image/png" in raw
    assert b"Content-Type: image/jpeg" in raw


def test_section_cover_mermaid_title_and_auto_fallback(tmp_path: Path):
    code = "%% title: 本节导图：风控判定\nflowchart TD\n  A[请求] --> B[放行]"
    assert extract_mermaid_title(code) == "本节导图：风控判定"

    cov = render_section_cover(
        {
            "title": "本节导图：法律红线与合规边界",
            "summary": "个人行政违法与刑事红线泾渭分明",
            "points": [
                {"head": "个人自用", "desc": "行政处罚有上限"},
                {"head": "贩卖帮翻", "desc": "触及刑法285条红线"},
                {"head": "实名自曝", "desc": "国内App走代理风险最高"},
            ],
        },
        tmp_path / "sec_cover.png",
        section_index=3,
    )
    assert cov and cov.is_file()

    # Section missing explicit diagram gets auto-synthesized sectionmap from ### subheadings
    md_no_diag = "## 一、无图测试章节\n\n### 子标题A\n内容1\n\n### 子标题B\n内容2\n"
    ensured = ensure_section_visuals(md_no_diag)
    assert "```sectionmap" in ensured
    assert "子标题A" in ensured and "子标题B" in ensured


def test_deduplicate_timestamp_clusters():
    from bili_drop.pipeline.summarizer import deduplicate_timestamp_clusters

    raw = "观点A [08:11] [08:14] [08:23]，观点B [10:05]、[10:09]。"
    cleaned = deduplicate_timestamp_clusters(raw)
    assert cleaned == "观点A [08:11]，观点B [10:05]。"


def test_normalize_cjk_strong_markdown_renders_bold_without_raw_asterisks():
    from bili_drop.mailer.renderer import _MD, normalize_cjk_strong_markdown

    src = (
        "- **【课代表】**社会观察所（赞 424）：观点总结\n"
        "- **【高赞玩梗】**Axelord404（赞 4727）：留言\n"
        "- 这是**“伪装太假”**导致的封禁，代码示例 `**【不动】**测试`\n"
    )
    fixed = normalize_cjk_strong_markdown(src)
    html_out = _MD.render(fixed)
    assert "<strong>【课代表】</strong>" in html_out
    assert "<strong>【高赞玩梗】</strong>" in html_out
    assert "<strong>“伪装太假”</strong>" in html_out
    assert "**【课代表】**" not in html_out
    assert "**【高赞玩梗】**" not in html_out
    # Inline code span must remain untouched
    assert "<code>**【不动】**测试</code>" in html_out


def test_overflow_sectionmap_never_leaks_raw_json_and_pre_wraps(tmp_path):
    from bili_drop.mailer.renderer import MAX_SECTION_MAPS, render_report_email
    from bili_drop.models import BriefSummary, ContentBundle

    blocks = []
    for i in range(MAX_SECTION_MAPS + 2):
        blocks.append(
            f'## 第{i + 1}章\n\n```sectionmap\n'
            f'{{"title":"本节导图：{i + 1}","summary":"摘要内容","points":[{{"head":"点A","desc":"描述A"}}]}}\n```\n'
        )
    blocks.append("\n```python\n" + "x = '" + "a" * 240 + "'\n```\n")
    bundle = ContentBundle(
        platform="bilibili",
        canonical_id="BV1WrapGuard",
        title="宽表格与溢出导图回归测试",
        canonical_url="https://www.bilibili.com/video/BV1WrapGuard",
    )
    rendered = render_report_email(
        bundle,
        BriefSummary(one_liner="结论"),
        "\n".join(blocks),
        archive_filename="raw.zip",
        assets_dir=tmp_path,
    )
    assert "language-sectionmap" not in rendered.html_email
    assert "table-layout:fixed" in rendered.html_email
    assert "white-space:pre-wrap" in rendered.html_email
