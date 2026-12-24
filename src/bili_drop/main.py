"""FastAPI application factory & lifespan wiring for BiliDrop."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Settings, get_settings
from .db import Database
from .mailer.smtp import send_plain_notice
from .pipeline.worker import TaskWorker
from .readers import ReaderRegistry
from .readers.bilibili import BilibiliReader
from .readers.bilibili.auth import BilibiliAuthManager
from .web.api_admin import router as admin_router
from .web.api_public import router as public_router

STATIC_DIR = Path(__file__).parent / "web" / "static"


def create_app(
    settings: Optional[Settings] = None,
    *,
    start_worker: bool = True,
) -> FastAPI:
    cfg = settings or get_settings()
    cfg.ensure_dirs()
    db = Database(cfg.db_path, cfg.secrets_dir)

    def _alert_admin_relogin(detail: str) -> None:
        if cfg.admin_email:
            send_plain_notice(
                cfg,
                to_email=cfg.admin_email,
                subject="【BiliDrop 告警】B 站登录态已失效，请扫码续期",
                body_text=(
                    "BiliDrop 后台检测到 B 站共享 Cookie 无法自动续期，需要管理员重新扫码登录：\n\n"
                    f"- 详情：{detail}\n"
                    f"- 管理后台：{cfg.normalized_public_base_url}/admin\n\n"
                    "扫码前，普通公开视频仍可降级处理（无 AI 字幕时会自动走语音转写）。"
                ),
            )

    bili_auth = BilibiliAuthManager(cfg.bili_session_path, db, on_relogin_needed=_alert_admin_relogin)
    registry = ReaderRegistry()
    registry.register(BilibiliReader(cfg, bili_auth))
    worker = TaskWorker(cfg, db, registry, bili_auth)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_worker:
            worker.start()
        try:
            yield
        finally:
            if start_worker:
                worker.stop()

    app = FastAPI(
        title="BiliDrop (哔哩投递箱)",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.bili_auth = bili_auth
    app.state.registry = registry
    app.state.worker = worker

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(public_router)
    app.include_router(admin_router)
    return app


app = create_app()
