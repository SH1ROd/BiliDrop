"""Single-concurrency background worker + daily Bilibili cookie refresh housekeeping loop."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ..config import Settings
from ..db import Database
from ..mailer.renderer import RenderedEmail, render_report_email
from ..mailer.smtp import MailerError, send_plain_notice, send_report_email
from ..models import ContentBundle, SummaryResult, TaskRecord
from ..readers import ReaderError, ReaderRegistry
from ..readers.bilibili.auth import BilibiliAuthManager
from ..security import redact_secrets
from .archiver import build_raw_archive_zip
from .summarizer import SummarizationError, summarize_bundle

logger = logging.getLogger("bili_drop.worker")


class TaskWorker:
    """Polls SQLite `tasks` table sequentially (1 task at a time to protect DS718+ CPU/RAM)."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        registry: ReaderRegistry,
        bili_auth: BilibiliAuthManager,
        *,
        summarizer: Callable[..., SummaryResult] = summarize_bundle,
        email_sender: Callable[..., None] = send_report_email,
        notice_sender: Callable[..., None] = send_plain_notice,
    ) -> None:
        self.settings = settings
        self.db = db
        self.registry = registry
        self.bili_auth = bili_auth
        self._summarizer = summarizer
        self._email_sender = email_sender
        self._notice_sender = notice_sender

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_housekeeping = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.db.reset_stuck_tasks_on_startup()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="bilidrop-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def wake(self) -> None:
        self._wake_event.set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._maybe_housekeeping()
                task = self.db.claim_next_task()
                if task is not None:
                    self.process_task(task)
                    continue
            except Exception as exc:
                logger.exception("Worker loop unexpected error: %s", redact_secrets(str(exc), self.settings.secret_values()))
            self._wake_event.wait(timeout=max(0.5, self.settings.worker_poll_seconds))
            self._wake_event.clear()

    def _maybe_housekeeping(self) -> None:
        now = time.time()
        if now - self._last_housekeeping < 3600.0:
            return
        self._last_housekeeping = now
        try:
            self.bili_auth.maybe_refresh_cookie(force=False, now=now)
        except Exception as exc:
            logger.warning("Bilibili cookie refresh check error: %s", exc)

    def _step(self, task_id: str, status: str, detail: str) -> None:
        self.db.update_task(
            task_id,
            status=status,
            progress_step={"stage": status, "detail": detail},
        )

    def _bundle_from_cache(self, cache) -> ContentBundle:
        meta = cache.meta or {}
        return ContentBundle(
            platform=cache.platform,
            canonical_id=cache.canonical_id,
            part=cache.part,
            part_title=str(meta.get("part_title") or ""),
            canonical_url=cache.canonical_url,
            title=cache.title,
            author=cache.author,
            published_at=str(meta.get("published_at") or ""),
            duration_sec=int(meta.get("duration_sec") or 0),
            category=str(meta.get("category") or ""),
            tags=list(meta.get("tags") or []),
            stats=dict(meta.get("stats") or {}),
            chapters=list(meta.get("chapters") or []),
            transcript_source=str(meta.get("transcript_source") or "cached"),
            keyframes=list(cache.keyframes or []),
            warnings=list(meta.get("warnings") or []),
        )

    def _send_deliverables(
        self,
        *,
        to_email: str,
        rendered: RenderedEmail,
        archive_path: Optional[Path],
    ) -> None:
        att_files: list[Path] = []
        if rendered.report_pdf_path and Path(rendered.report_pdf_path).is_file():
            att_files.append(Path(rendered.report_pdf_path))
        if rendered.share_card_path and Path(rendered.share_card_path).is_file():
            att_files.append(Path(rendered.share_card_path))
        if rendered.report_md_path and Path(rendered.report_md_path).is_file():
            att_files.append(Path(rendered.report_md_path))
        if archive_path and Path(archive_path).is_file():
            att_files.append(Path(archive_path))
        try:
            self._email_sender(
                self.settings,
                to_email=to_email,
                rendered=rendered,
                attachment_path=archive_path,
                attachments=att_files,
            )
        except TypeError:
            # Backwards compatibility for test mock senders without `attachments` kwarg
            self._email_sender(
                self.settings,
                to_email=to_email,
                rendered=rendered,
                attachment_path=archive_path,
            )

    def process_task(self, task: TaskRecord) -> bool:
        """Process a single claimed task end-to-end. Returns True if finished successfully."""
        tid = task.id
        try:
            self._step(tid, "extracting", "解析分享链接与目标视频")
            reader, target = self.registry.resolve(task.raw_input)
            self.db.update_task(
                tid,
                platform=target.platform,
                canonical_id=target.canonical_id,
                part=target.part,
                canonical_url=target.canonical_url,
            )

            # 1. Check cross-member family cache first
            if not task.force_refresh:
                cached = self.db.get_valid_cache(target.cache_key)
                if cached and (not cached.archive_zip_path or Path(cached.archive_zip_path).is_file()):
                    self.db.update_task(
                        tid,
                        title=cached.title,
                        cache_hit=True,
                        cache_id=cached.id,
                        status="sending",
                        progress_step={"stage": "cache_hit", "detail": "命中共享缓存，直接发送邮件"},
                    )
                    archive_path = Path(cached.archive_zip_path) if cached.archive_zip_path else None
                    bundle_stub = self._bundle_from_cache(cached)
                    rendered = render_report_email(
                        bundle_stub,
                        cached.brief,
                        cached.deep_markdown,
                        archive_filename=archive_path.name if archive_path else "raw_archive.zip",
                        assets_dir=archive_path.parent if archive_path else self.settings.cache_dir,
                        model_info=str((cached.meta or {}).get("model_deep") or self.settings.llm_deep_model),
                        cache_hit=True,
                        repo_url=self.settings.project_repo_url,
                    )
                    self._send_deliverables(
                        to_email=task.member_email,
                        rendered=rendered,
                        archive_path=archive_path,
                    )
                    self.db.finalize_task_done_and_charge(
                        tid,
                        cache_id=cached.id,
                        progress_detail=f"已通过缓存发送至 {task.member_email}",
                    )
                    return True

            # 2. Full extraction
            safe_dir = f"{target.platform}_{target.canonical_id}_p{target.part}"
            work_dir = self.settings.cache_dir / safe_dir
            bundle = reader.extract(
                target,
                work_dir,
                on_progress=lambda st, msg: self._step(tid, st, msg),
            )
            self.db.update_task(
                tid,
                title=bundle.title,
                canonical_id=bundle.canonical_id,
                part=bundle.part,
                canonical_url=bundle.canonical_url,
            )

            asr_secs = float(bundle.extra.get("asr_audio_seconds") or 0.0)
            if asr_secs > 0:
                self.db.record_usage(
                    task_id=tid,
                    stage="asr",
                    provider=self.settings.asr_dialect,
                    model=self.settings.asr_model,
                    audio_seconds=asr_secs,
                )

            # 3. AI Summarization (DeepSeek Agent Harness by default, legacy 2-pass fallback)
            try:
                summary = self._summarizer(
                    bundle,
                    self.settings,
                    on_stage=lambda st, msg: self._step(tid, st, msg),
                    work_dir=work_dir,
                )
            except TypeError:
                # Backwards compatibility for custom test summarizer callables without `work_dir`
                summary = self._summarizer(
                    bundle,
                    self.settings,
                    on_stage=lambda st, msg: self._step(tid, st, msg),
                )
            for rec in summary.usage_records:
                self.db.record_usage(
                    task_id=tid,
                    stage=str(rec.get("stage") or "llm"),
                    provider=str(rec.get("provider") or ""),
                    model=str(rec.get("model") or ""),
                    prompt_tokens=int(rec.get("prompt_tokens") or 0),
                    cache_hit_tokens=int(rec.get("cache_hit_tokens") or 0),
                    completion_tokens=int(rec.get("completion_tokens") or 0),
                    duration_ms=int(rec.get("duration_ms") or 0),
                )

            # 4. Raw archive ZIP + Layered HTML email rendering
            self._step(tid, "rendering", "打包原始归档附件并渲染移动端 HTML 研报")
            archive_zip = build_raw_archive_zip(bundle, work_dir)
            rendered: RenderedEmail = render_report_email(
                bundle,
                summary.brief,
                summary.deep_markdown,
                archive_filename=archive_zip.name,
                assets_dir=work_dir,
                model_info=summary.model_deep,
                cache_hit=False,
                repo_url=self.settings.project_repo_url,
            )
            preview_path = work_dir / "report_preview.html"
            preview_path.write_text(rendered.html_preview, encoding="utf-8")

            cache_row = self.db.save_cache(
                cache_key=bundle.cache_key,
                platform=bundle.platform,
                canonical_id=bundle.canonical_id,
                part=bundle.part,
                title=bundle.title,
                author=bundle.author,
                canonical_url=bundle.canonical_url,
                brief=summary.brief,
                deep_markdown=summary.deep_markdown,
                html_path=str(preview_path),
                archive_zip_path=str(archive_zip),
                keyframes=bundle.keyframes,
                meta={
                    "part_title": bundle.part_title,
                    "published_at": bundle.published_at,
                    "duration_sec": bundle.duration_sec,
                    "category": bundle.category,
                    "tags": bundle.tags,
                    "stats": bundle.stats,
                    "chapters": bundle.chapters,
                    "transcript_source": bundle.transcript_source,
                    "warnings": bundle.warnings,
                    "model_deep": summary.model_deep,
                    "model_brief": summary.model_brief,
                    "agent_meta": bundle.extra.get("agent_meta") or {},
                },
                ttl_days=self.settings.cache_ttl_days,
            )

            # 5. Deliver email (3 deliverables: .md + 3x share card + raw archive zip)
            self._step(tid, "sending", f"正在投递研报至 {task.member_email}")
            self._send_deliverables(
                to_email=task.member_email,
                rendered=rendered,
                archive_path=archive_zip,
            )
            self.db.finalize_task_done_and_charge(
                tid,
                cache_id=cache_row.id,
                progress_detail=f"研报已发送至 {task.member_email}",
            )
            return True

        except Exception as exc:
            clean_err = redact_secrets(f"{type(exc).__name__}: {exc}", self.settings.secret_values())[:400]
            non_retryable = isinstance(exc, (ReaderError,)) or (
                isinstance(exc, SummarizationError) and "内容不符" in str(exc)
            )
            if not non_retryable and task.retry_count < self.settings.max_retries:
                next_retry = task.retry_count + 1
                self.db.update_task(
                    tid,
                    status="queued",
                    retry_count=next_retry,
                    error_message=clean_err,
                    progress_step={"stage": "retry", "detail": f"第 {next_retry} 次自动重试：{clean_err[:120]}"},
                )
                return False

            self.db.update_task(
                tid,
                status="failed",
                error_message=clean_err,
                finished_at=time.time(),
                progress_step={"stage": "failed", "detail": clean_err[:180]},
            )
            # Notify submitter cleanly on permanent failure (best-effort)
            if not isinstance(exc, MailerError):
                try:
                    self._notice_sender(
                        self.settings,
                        to_email=task.member_email,
                        subject="【BiliDrop】视频研报生成未完成通知",
                        body_text=(
                            f"你好，{task.member_name}：\n\n"
                            f"你刚才投递的 B 站视频未能顺利完成研报生成。\n"
                            f"- 原始输入：{task.raw_input[:200]}\n"
                            f"- 原因摘要：{clean_err}\n\n"
                            "你可以稍后重新分享一次，或联系管理员在后台核查重试。\n"
                            "（本次生成未完成，系统不会扣除你的研报点数。）"
                        ),
                    )
                except Exception:
                    pass
            return False
