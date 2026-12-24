"""Offline tests for 2-pass summarizer, raw archive ZIP, HTML email rendering, MIME & TaskWorker cache reuse."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from bili_drop.ai.client import LLMResponse
from bili_drop.config import Settings
from bili_drop.db import Database
from bili_drop.mailer.renderer import render_report_email
from bili_drop.mailer.smtp import build_mime_message
from bili_drop.models import ContentBundle
from bili_drop.pipeline.archiver import build_raw_archive_zip
from bili_drop.pipeline.summarizer import SummarizationError, linkify_timestamps, summarize_bundle
from bili_drop.pipeline.worker import TaskWorker
from bili_drop.readers import BaseReader, ReaderRegistry, ResolvedTarget
from bili_drop.readers.bilibili.auth import BilibiliAuthManager


def _sample_bundle(tmp_path: Path) -> ContentBundle:
    kf_path = tmp_path / "frame_01_65s.jpg"
    Image.new("RGB", (320, 180), (27, 59, 90)).save(kf_path, "JPEG")
    return ContentBundle(
        platform="bilibili",
        canonical_id="BV1TestDemo99",
        part=2,
        part_title="实战部署",
        canonical_url="https://www.bilibili.com/video/BV1TestDemo99?p=2",
        title="群晖 NAS 轻量 Docker 服务实战指南",
        author="极客老王",
        published_at="2026-12-20 12:00",
        duration_sec=620,
        stats={"view": 88500, "like": 4200, "coin": 1800, "favorite": 3600, "reply": 210},
        description="仓库地址 https://github.com/example/nas-guide",
        external_links=[{"url": "https://github.com/example/nas-guide", "kind": "github", "source": "description"}],
        chapters=[
            {"start_sec": 0, "timestamp": "00:00", "title": "硬件约束分析"},
            {"start_sec": 185, "timestamp": "03:05", "title": "Caddy 反向代理配置"},
        ],
        transcript_source="subtitle:zh",
        transcript_segments=[
            {"start_sec": 5.0, "end_sec": 15.0, "timestamp": "00:05", "text": "大家好，今天讲如何在 J3455 群晖上跑轻量服务。"},
            {"start_sec": 185.0, "end_sec": 210.0, "timestamp": "03:05", "text": "Caddy v2 可以自动签发证书并做内网隔离。"},
        ],
        comments=[
            {
                "rpid": 1001,
                "author": "极客老王",
                "like": 520,
                "rcount": 2,
                "pinned": True,
                "content": "置顶补充：记得在 docker-compose 里加 mem_limit 限制内存。",
                "subreplies": [{"author": "路人甲", "like": 30, "content": "实测 1G 上限很稳！"}],
            }
        ],
        danmaku=[
            {"time_sec": 65.0, "timestamp": "01:05", "text": "课代表来了"},
            {"time_sec": 190.0, "timestamp": "03:10", "text": "Caddy 确实比 Nginx 省心"},
        ],
        danmaku_peaks=[
            {"start_sec": 180, "end_sec": 195, "timestamp": "03:00", "count": 18, "sample_texts": ["Caddy 确实省心"]}
        ],
        keyframes=[
            {
                "index": 1,
                "path": str(kf_path),
                "filename": kf_path.name,
                "seconds": 65,
                "timestamp": "01:05",
                "reason": "scene",
                "size_bytes": kf_path.stat().st_size,
            }
        ],
    )


def _mock_llm_factory():
    calls = {"count": 0}

    def fake_llm(**kwargs) -> LLMResponse:
        calls["count"] += 1
        if calls["count"] == 1:
            return LLMResponse(
                text=(
                    "## 一、J3455 硬件约束与轻量架构\n\n"
                    "UP 主在 [00:05] 指出，低功耗 NAS 应避免重型中间件，优先 SQLite。\n\n"
                    "{{FRAME:1|架构总览图：FastAPI + SQLite 单容器方案}}\n\n"
                    "## 二、Caddy v2 反代与安全隔离\n\n"
                    "在 [03:05] 演示了 Caddy v2 自动 HTTPS 与 `/admin` 局域网限制。\n\n"
                    "## 评论区精华：课代表、补充与避坑\n\n"
                    "- UP 主置顶补充：务必设置 `mem_limit: 1g`。\n"
                ),
                model="deepseek-flash",
                provider="api.deepseek.com",
                prompt_tokens=1200,
                completion_tokens=450,
                duration_ms=800,
            )
        return LLMResponse(
            text=json.dumps(
                {
                    "one_liner": "低功耗群晖用 FastAPI+SQLite+Caddy 单容器即可稳定跑满全套自动研报服务。",
                    "verdict": {
                        "worth_watching": "看本研报即可，关键配置已完整提炼",
                        "audience": "群晖 NAS 玩家与家庭自建服务用户",
                        "pitfall_alert": "评论区提醒务必配置 mem_limit，防止 ffmpeg 吃满内存",
                    },
                    "quick_takeaways": [
                        {"title": "轻量单容器架构", "detail": "抛弃 Redis/PG，SQLite WAL 足够 5~6 人家庭使用。", "timestamp": "00:05"},
                        {"title": "Caddy 自动 HTTPS", "detail": "用 Caddy 反代并将管理后台限制在局域网段。", "timestamp": "03:05"},
                    ],
                    "keywords": ["群晖NAS", "Docker", "Caddy"],
                },
                ensure_ascii=False,
            ),
            model="deepseek-flash",
            provider="api.deepseek.com",
            prompt_tokens=600,
            completion_tokens=200,
            duration_ms=300,
        )

    return fake_llm, calls


def test_linkify_timestamps(tmp_path: Path):
    bundle = _sample_bundle(tmp_path)
    out = linkify_timestamps("见 [03:05] 和 [1:01:02]，不要改已有 [00:10](https://example.com)。", bundle)
    assert "[03:05](https://www.bilibili.com/video/BV1TestDemo99?p=2&t=185)" in out
    assert "[1:01:02](https://www.bilibili.com/video/BV1TestDemo99?p=2&t=3662)" in out
    assert "[00:10](https://example.com)" in out


def test_two_pass_summarizer_archive_and_email_layers(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", llm_api_key="sk-test-key-123456")
    bundle = _sample_bundle(tmp_path)
    fake_llm, calls = _mock_llm_factory()

    summary = summarize_bundle(bundle, settings, llm_caller=fake_llm)
    assert calls["count"] == 2
    assert summary.brief.one_liner.startswith("低功耗群晖")
    assert len(summary.brief.quick_takeaways) == 2

    zip_path = build_raw_archive_zip(bundle, tmp_path / "out")
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert names == {"01_transcript.md", "02_comments.md", "03_danmaku.txt", "04_metadata.json"}
        assert "J3455" in zf.read("01_transcript.md").decode("utf-8")
        assert "置顶补充" in zf.read("02_comments.md").decode("utf-8")
        assert "课代表来了" in zf.read("03_danmaku.txt").decode("utf-8")

    rendered = render_report_email(bundle, summary.brief, summary.deep_markdown, archive_filename=zip_path.name)
    # Layer 1 (3-min brief) MUST appear before Layer 2 (deep notes)
    pos_brief = rendered.html_email.find("3 分钟速览")
    pos_deep = rendered.html_email.find("深度笔记与多维拆解")
    pos_attach = rendered.html_email.find(zip_path.name)
    assert 0 < pos_brief < pos_deep < pos_attach
    # Clickable timestamp deep link + CID inline image present
    assert "https://www.bilibili.com/video/BV1TestDemo99?p=2&amp;t=185" in rendered.html_email
    assert 'src="cid:frame_1"' in rendered.html_email
    assert "data:image/jpeg;base64," in rendered.html_preview

    mime_msg = build_mime_message(
        from_name="BiliDrop",
        from_email="bot@qq.com",
        to_email="member@qq.com",
        rendered=rendered,
        attachment_path=zip_path,
    )
    raw_mime = mime_msg.as_bytes()
    assert b"Content-ID: <frame_1>" in raw_mime
    assert zip_path.name.encode("utf-8") in raw_mime


def test_summarizer_aborts_on_mismatch(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", llm_api_key="sk-test-key-123456")
    bundle = _sample_bundle(tmp_path)

    def mismatch_llm(**kwargs) -> LLMResponse:
        return LLMResponse(
            text="【内容不符】正文实际为网站登录错误页面，与 NAS 教程无关。",
            model="deepseek-flash",
            provider="api.deepseek.com",
            prompt_tokens=100,
            completion_tokens=20,
            duration_ms=100,
        )

    with pytest.raises(SummarizationError, match="内容不符"):
        summarize_bundle(bundle, settings, llm_caller=mismatch_llm)


def test_worker_end_to_end_and_cross_member_cache_hit(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", llm_api_key="sk-test-key-123456")
    settings.ensure_dirs()
    db = Database(settings.db_path, settings.secrets_dir)
    auth = BilibiliAuthManager(settings.bili_session_path, db)

    m1, _ = db.create_member("爸爸", "dad@qq.com")
    m2, _ = db.create_member("妈妈", "mom@gmail.com")

    extract_calls = {"count": 0}
    sample = _sample_bundle(tmp_path)

    class FakeBiliReader(BaseReader):
        platform = "bilibili"

        def can_handle(self, raw_input: str) -> bool:
            return "BV1TestDemo99" in raw_input

        def resolve(self, raw_input: str) -> ResolvedTarget:
            return ResolvedTarget(
                platform="bilibili",
                canonical_id="BV1TestDemo99",
                part=2,
                canonical_url="https://www.bilibili.com/video/BV1TestDemo99?p=2",
            )

        def extract(self, target: ResolvedTarget, work_dir: Path, *, on_progress=None) -> ContentBundle:
            extract_calls["count"] += 1
            return sample

    registry = ReaderRegistry()
    registry.register(FakeBiliReader())

    fake_llm, llm_calls = _mock_llm_factory()
    sent_emails: list[dict] = []

    def fake_send(_settings, *, to_email: str, rendered, attachment_path=None):
        sent_emails.append({"to": to_email, "subject": rendered.subject, "zip": str(attachment_path)})

    worker = TaskWorker(
        settings,
        db,
        registry,
        auth,
        summarizer=lambda b, s, on_stage=None: summarize_bundle(b, s, llm_caller=fake_llm, on_stage=on_stage),
        email_sender=fake_send,
    )

    # Member 1 submits -> full pipeline runs
    t1 = db.create_task(member_id=m1.id, raw_input="分享 https://www.bilibili.com/video/BV1TestDemo99?p=2", platform="bilibili")
    claimed1 = db.claim_next_task()
    assert claimed1 and claimed1.id == t1.id
    assert worker.process_task(claimed1) is True
    done1 = db.get_task(t1.id)
    assert done1 and done1.status == "done" and done1.cache_hit is False
    assert extract_calls["count"] == 1
    assert llm_calls["count"] == 2
    assert sent_emails[0]["to"] == "dad@qq.com"

    # Member 2 submits same video -> cache HIT, zero extra extract or LLM calls!
    t2 = db.create_task(member_id=m2.id, raw_input="BV1TestDemo99", platform="bilibili")
    claimed2 = db.claim_next_task()
    assert claimed2 and claimed2.id == t2.id
    assert worker.process_task(claimed2) is True
    done2 = db.get_task(t2.id)
    assert done2 and done2.status == "done" and done2.cache_hit is True
    assert extract_calls["count"] == 1
    assert llm_calls["count"] == 2
    assert len(sent_emails) == 2
    assert sent_emails[1]["to"] == "mom@gmail.com"


def test_deliverables_md_share_card_and_multi_attachments(tmp_path):
    from PIL import Image
    from bili_drop.mailer.renderer import render_report_email
    from bili_drop.mailer.smtp import build_mime_message
    from bili_drop.models import BriefSummary, ContentBundle, TakeawayItem

    bundle = ContentBundle(
        platform="bilibili",
        canonical_id="BV1ShareCard9",
        part=1,
        canonical_url="https://www.bilibili.com/video/BV1ShareCard9",
        title="深度拆解：手机刷 B 站如何自动产出精装研报",
        author="测试UP",
        published_at="2026-12-22",
        duration_sec=1245,
        tags=["效率", "开源"],
        transcript_source="subtitle:zh",
    )
    brief = BriefSummary(
        one_liner="移动端随手投递 + 五维精读 + 3x 矢量信息图，彻底解决收藏夹吃灰。",
        worth_watching="强烈推荐收藏精读",
        audience="长视频深度学习者与 NAS 玩家",
        pitfall_alert="评论区高赞提醒：老旧固件需先升级 Docker 版本。",
        quick_takeaways=[
            TakeawayItem(title="五维采集", detail="融合字幕、画面、评论楼中楼与弹幕高能。", timestamp="02:15"),
            TakeawayItem(title="三件套交付", detail="HTML 研报 + 独立 Markdown + 3x 速览图卡。", timestamp="08:40"),
        ],
        keywords=["开源", "研报", "NAS"],
    )
    deep_md = (
        "## 一、核心拆解\n\n"
        "正文详见 [02:15] 的完整演示。\n\n"
        "{{FRAME:1|系统架构界面展示}}\n\n"
        "结论非常明确。"
    )
    zip_path = tmp_path / "BV1ShareCard9_raw_archive.zip"
    zip_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    rendered = render_report_email(
        bundle,
        brief,
        deep_md,
        archive_filename=zip_path.name,
        assets_dir=tmp_path,
        model_info="deepseek-flash",
        repo_url="https://github.com/example/BiliDrop",
    )
    assert rendered.report_md_path and Path(rendered.report_md_path).is_file()
    assert rendered.share_card_path and Path(rendered.share_card_path).is_file()

    md_text = Path(rendered.report_md_path).read_text(encoding="utf-8")
    assert md_text.startswith("---\n")
    assert 'generated_by: "BiliDrop"' in md_text
    assert "{{FRAME:1" not in md_text
    assert "https://www.bilibili.com/video/BV1ShareCard9?t=135" in md_text
    assert "https://github.com/example/BiliDrop" in rendered.html_email
    assert "免责声明" in rendered.html_email

    with Image.open(rendered.share_card_path) as im:
        assert im.format == "PNG"
        assert im.width == 1080
        assert im.height >= 600

    pdf_dummy = tmp_path / "BV1ShareCard9_report.pdf"
    pdf_dummy.write_bytes(b"%PDF-1.7\n%dummy\n")

    msg = build_mime_message(
        from_name="BiliDrop",
        from_email="bot@example.com",
        to_email="user@example.com",
        rendered=rendered,
        attachments=[pdf_dummy, Path(rendered.report_md_path), Path(rendered.share_card_path), zip_path],
    )
    attached_names = [
        p.get_filename()
        for p in msg.walk()
        if p.get_content_disposition() == "attachment"
    ]
    assert "BV1ShareCard9_report.pdf" in attached_names
    assert "BV1ShareCard9_report.md" in attached_names
    assert "BV1ShareCard9_share_card.png" in attached_names
    assert "BV1ShareCard9_raw_archive.zip" in attached_names


def test_worker_duration_guard_and_credit_no_charge_on_failure(tmp_path):
    from bili_drop.config import Settings
    from bili_drop.db import Database
    from bili_drop.pipeline.worker import TaskWorker
    from bili_drop.readers import BaseReader, ReaderError, ReaderRegistry, ResolvedTarget
    from bili_drop.readers.bilibili.auth import BilibiliAuthManager

    settings = Settings(data_dir=tmp_path / "data", max_video_duration_minutes=180)
    db = Database(settings.db_path, settings.secrets_dir)
    auth = BilibiliAuthManager(settings.bili_session_path, db)
    m, _ = db.create_member("限次用户", "limited@qq.com", credits_remaining=3, daily_limit=5, allow_force_refresh=False)

    class TooLongReader(BaseReader):
        platform = "bilibili"
        def can_handle(self, raw_input: str) -> bool:
            return True
        def resolve(self, raw_input: str) -> ResolvedTarget:
            return ResolvedTarget(platform="bilibili", canonical_id="BV1TooLong99", part=1, canonical_url="https://www.bilibili.com/video/BV1TooLong99")
        def extract(self, target, work_dir, *, on_progress=None):
            raise ReaderError("该视频单集时长约 240 分钟，超过当前系统上限（180 分钟），已自动取消处理且不扣次数")

    notices = []
    registry = ReaderRegistry()
    registry.register(TooLongReader())
    worker = TaskWorker(
        settings,
        db,
        registry,
        auth,
        notice_sender=lambda s, **kw: notices.append(kw),
    )

    task, err = db.submit_member_task_checked(member_id=m.id, raw_input="BV1TooLong99", platform="bilibili")
    assert err is None and task is not None
    claimed = db.claim_next_task()
    assert claimed is not None
    assert worker.process_task(claimed) is False

    failed = db.get_task(task.id)
    assert failed and failed.status == "failed" and failed.credit_charged is False
    assert db.get_member(m.id).credits_remaining == 3
    assert len(notices) == 1 and "不会扣除" in notices[0]["body_text"]
