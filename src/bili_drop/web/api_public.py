"""Public endpoints: Member Token submission API, task status, Android PWA manifest & /share page."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from ..config import Settings
from ..db import Database
from ..models import MemberRecord
from ..pipeline.worker import TaskWorker
from ..readers import ReaderRegistry
from .progress import estimate_task_progress

STATIC_DIR = Path(__file__).parent / "static"

router = APIRouter()


class SubmitRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000, description="分享文案或 B 站视频链接")
    token: Optional[str] = Field(default=None, description="可选：当未通过 Authorization Bearer 传递时放此处")
    force_refresh: bool = Field(default=False, description="是否忽略共享缓存强制重新生成")


def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return authorization.strip()


def _get_state(request: Request) -> tuple[Settings, Database, ReaderRegistry, TaskWorker]:
    st = request.app.state
    return st.settings, st.db, st.registry, st.worker


def require_member(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_member_token: Optional[str] = Header(default=None),
) -> MemberRecord:
    _, db, _, _ = _get_state(request)
    token = _extract_bearer(authorization) or (x_member_token or "").strip()
    member = db.get_member_by_token(token)
    if not member:
        raise HTTPException(status_code=401, detail="成员 Token 无效或已被停用，请联系管理员重新配置")
    return member


@router.get("/health")
def health(request: Request):
    _, db, registry, _ = _get_state(request)
    return {
        "status": "ok",
        "queued": db.count_queued_tasks(),
        "platforms": registry.list_platforms(),
    }


@router.get("/api/v1/me")
def member_me(request: Request, member: MemberRecord = Depends(require_member)):
    settings, db, _, _ = _get_state(request)
    today_used = db.count_today_tasks_for_member(member.id)
    active_tasks = db.count_active_tasks_for_member(member.id)
    maint = db.get_maintenance_mode()
    saved_guides = db.get_state("onboarding_guides") or {}
    legacy_ios = db.get_state("ios_onboarding_config") or {}
    ios_shortcut_url = (
        str(saved_guides.get("ios_shortcut_url") or legacy_ios.get("shortcut_url") or settings.ios_shortcut_url or "").strip()
    )
    apk_url = (
        str(saved_guides.get("android_apk_url") or "").strip()
        or f"{settings.normalized_public_base_url}/downloads/bilidrop.apk"
    )
    return {
        "id": member.id,
        "name": member.name,
        "email": member.email,
        "credits_remaining": member.credits_remaining,
        "is_unlimited": member.credits_remaining < 0,
        "daily_limit": member.daily_limit,
        "daily_used": today_used,
        "active_tasks": active_tasks,
        "max_active_tasks": settings.max_active_tasks_per_member,
        "allow_force_refresh": member.allow_force_refresh,
        "maintenance": maint,
        "ios_shortcut_url": ios_shortcut_url,
        "android_apk_url": apk_url,
    }


@router.post("/api/v1/submit", status_code=202)
def submit_video(
    body: SubmitRequest,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_member_token: Optional[str] = Header(default=None),
):
    settings, db, registry, worker = _get_state(request)
    token = _extract_bearer(authorization) or (x_member_token or "").strip() or (body.token or "").strip()
    member = db.get_member_by_token(token)
    if not member:
        msg = "成员 Token 无效或已停用，请检查快捷指令 / 手机端绑定配置"
        return JSONResponse(status_code=401, content={"ok": False, "detail": msg, "message": msg})

    reader = registry.match(body.text)
    if reader is None:
        supported = "、".join(registry.list_platforms())
        msg = f"暂仅支持 {supported} 链接（未能从分享文案中识别出支持的视频链接）"
        return JSONResponse(status_code=400, content={"ok": False, "detail": msg, "message": msg})

    task, err = db.submit_member_task_checked(
        member_id=member.id,
        raw_input=body.text.strip(),
        platform=reader.platform,
        force_refresh=body.force_refresh,
        max_active_tasks_per_member=settings.max_active_tasks_per_member,
    )
    if err is not None or task is None:
        code, msg = err or (400, "提交失败")
        return JSONResponse(status_code=code, content={"ok": False, "detail": msg, "message": msg})

    worker.wake()
    credits_note = ""
    if member.credits_remaining >= 0:
        credits_note = f"（成功后扣 1 次，当前剩余 {member.credits_remaining} 次）"
    return {
        "ok": True,
        "task_id": task.id,
        "status": task.status,
        "platform": reader.platform,
        "member_name": member.name,
        "member_email": member.email,
        "credits_remaining": member.credits_remaining,
        "message": f"已收到！正在为 {member.name} 生成深度研报，完成后将发送至 {member.email}{credits_note}",
    }


@router.get("/api/v1/tasks/{task_id}")
def get_task_status(task_id: str, request: Request, member: MemberRecord = Depends(require_member)):
    _, db, _, _ = _get_state(request)
    task = db.get_task(task_id)
    if not task or task.member_id != member.id:
        raise HTTPException(status_code=404, detail="任务不存在")
    est = estimate_task_progress(task, queued_ahead=max(0, db.count_queued_tasks() - (1 if task.status == "queued" else 0)))
    return {
        "task_id": task.id,
        "status": task.status,
        "platform": task.platform,
        "title": task.title,
        "canonical_url": task.canonical_url,
        "cache_hit": task.cache_hit,
        "error_message": task.error_message,
        "progress": task.progress,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        **est,
    }


@router.get("/manifest.json")
def pwa_manifest():
    return JSONResponse(
        content={
            "name": "BiliDrop 哔哩投递箱",
            "short_name": "BiliDrop",
            "description": "随手分享 B 站视频，自动生成深度研报发往邮箱",
            "start_url": "/share",
            "scope": "/",
            "display": "standalone",
            "background_color": "#F3F5F8",
            "theme_color": "#1B3B5A",
            "icons": [
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                {"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            ],
            "share_target": {
                "action": "/share",
                "method": "GET",
                "params": {
                    "title": "title",
                    "text": "text",
                    "url": "url",
                },
            },
        },
        media_type="application/manifest+json",
    )


@router.get("/sw.js")
def pwa_service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@router.get("/")
@router.get("/share")
def share_page():
    return FileResponse(
        STATIC_DIR / "share.html",
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/downloads/bilidrop.apk")
def download_android_apk(request: Request):
    settings, _, _, _ = _get_state(request)
    apk_path = settings.data_dir / "releases" / "BiliDrop.apk"
    if not apk_path.is_file():
        raise HTTPException(status_code=404, detail="Android APK 尚未上传至服务端")
    return FileResponse(
        apk_path,
        media_type="application/vnd.android.package-archive",
        filename="BiliDrop.apk",
    )
