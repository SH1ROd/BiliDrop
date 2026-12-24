"""Admin endpoints (/admin & /api/admin/*): Bilibili QR login/refresh, family members, tasks & reports."""

from __future__ import annotations

import csv
import hmac
import io
import json
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..ai.billing import current_pricing_period, fetch_deepseek_balance
from ..config import Settings
from ..db import Database
from ..pipeline.worker import TaskWorker
from ..readers.bilibili.auth import BilibiliAuthManager
from ..security import decrypt_value, make_admin_session_cookie, redact_secrets, verify_admin_session_cookie
from .progress import estimate_task_progress

STATIC_DIR = Path(__file__).parent / "static"
ADMIN_COOKIE_NAME = "bilidrop_admin"

router = APIRouter()


class AdminLoginRequest(BaseModel):
    password: str = Field(..., min_length=1)


class CreateMemberRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    email: str = Field(..., min_length=3, max_length=160)
    credits_remaining: int = Field(default=-1, ge=-1, le=100000)
    daily_limit: int = Field(default=0, ge=0, le=1000)
    allow_force_refresh: bool = Field(default=True)
    note: str = Field(default="", max_length=120)


class UpdateMemberRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    email: Optional[str] = Field(default=None, min_length=3, max_length=160)
    enabled: Optional[bool] = None
    credits_remaining: Optional[int] = Field(default=None, ge=-1, le=100000)
    daily_limit: Optional[int] = Field(default=None, ge=0, le=1000)
    allow_force_refresh: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=120)


class AdjustCreditsRequest(BaseModel):
    delta: Optional[int] = Field(default=None, ge=-10000, le=10000)
    set_credits: Optional[int] = Field(default=None, ge=-1, le=100000)


class MaintenanceModeRequest(BaseModel):
    enabled: bool = False
    message: str = Field(default="", max_length=240)


class RetryTaskRequest(BaseModel):
    force_refresh: bool = False


class CleanCacheRequest(BaseModel):
    mode: str = Field(default="expired", pattern="^(expired|all)$")


class UpdateIosGuideRequest(BaseModel):
    shortcut_url: str = Field(default="", max_length=500)
    template: str = Field(default="", max_length=4000)
    reset_default: bool = False


class UpdateOnboardingGuidesRequest(BaseModel):
    platform: str = Field(default="all", pattern="^(all|web|ios|android)$")
    web_template: Optional[str] = Field(default=None, max_length=4000)
    ios_shortcut_url: Optional[str] = Field(default=None, max_length=500)
    ios_template: Optional[str] = Field(default=None, max_length=4000)
    android_apk_url: Optional[str] = Field(default=None, max_length=500)
    android_template: Optional[str] = Field(default=None, max_length=4000)
    reset_default: bool = False


DEFAULT_IOS_SHORTCUT_URL = ""
DEFAULT_WEB_GUIDE_TEMPLATE = """BiliDrop（B 站视频深度研报 · 纯网页免安装直用）
功能：复制 B 站视频链接贴入网页发送，约 2 分钟自动生成图文研报（3 分钟速览、深度笔记、超清矢量导图、连续无分页精装 PDF、一图速览精华卡、纯净 Markdown 笔记及原始字幕/评论附件）并发送至绑定邮箱。

【使用方法（手机 / 电脑 / iPad 通用，免安装任何软件）】
1. 在浏览器打开你的专属投递链接（已自动绑定邮箱，无需登录 B 站账号）：
{bind_url}
2. 刷到 B 站视频 → 点击「分享 → 复制链接」→ 回到网页粘贴并点「封缄投递」。
3. 进阶省步技巧（可选）：在手机浏览器菜单中点击「添加到主屏幕」，以后点桌面图标直接点大红按钮即可一键读取剪贴板投递。

【说明】
- 仅支持公开可播放的 B 站投稿视频（单集 ≤ 3 小时，不支持直播间与付费内容）。
- 若单次生成出错未送达邮件，系统不会扣除点数。
- 首封邮件若进入垃圾箱，标记为非垃圾邮件即可正常接收后续推送。"""
DEFAULT_IOS_GUIDE_TEMPLATE = """BiliDrop（B 站视频深度研报 · iOS 快捷指令）
功能：分享 B 站视频后，约 2 分钟自动生成图文研报（3 分钟速览、深度笔记、章节导图及原始字幕/评论附件）并发送至绑定邮箱。

【首次配置】
1. 打开链接添加快捷指令（微信内若无法跳转，点右上角「···」选「在 Safari 浏览器中打开」）：
{shortcut_url}
2. 添加后在「快捷指令」App 中点 BiliDrop 卡片右上角「···」。
3. 删除顶部「文本」框中的占位提示，粘贴下方专属 Token，点右上角「完成」：
{token}

【使用方法】
1. 哔哩哔哩 App 视频页 → 分享 → 更多 → BiliDrop。
2. 首次运行弹出联网权限提示时，选择「始终允许」。
3. 顶部弹出「已收到」通知即投递成功，无需停留等待，约 2 分钟后查收邮件。

【说明】
- 仅支持 B 站投稿视频（不支持直播间）。
- 首封邮件若进入垃圾箱，标记为非垃圾邮件即可正常接收后续推送。"""

DEFAULT_ANDROID_GUIDE_TEMPLATE = """BiliDrop（B 站视频深度研报 · Android 伴侣端）
功能：分享 B 站视频后，约 2 分钟自动生成图文研报（3 分钟速览、深度笔记、章节导图及原始字幕/评论附件）并发送至绑定邮箱。

【首次配置】
1. 手机浏览器打开地址下载并安装 BiliDrop（约 660 KB）：
{apk_url}
2. 复制下方专属 Token，打开 BiliDrop 点「粘贴 → 验证并绑定」：
{token}

【使用方法】
1. 哔哩哔哩 App 视频页 → 分享 → 更多 → BiliDrop。
2. 底部滑出接单提示即投递成功，停留原视频不跳屏，约 2 分钟后查收邮件。
3. 如需在通知栏查看实时进度，可在 App 右上角「偏好设置」中开启（默认关闭）。

【说明】
- 仅支持 B 站投稿视频（不支持直播间）。
- 首封邮件若进入垃圾箱，标记为非垃圾邮件即可正常接收后续推送。"""


def _default_apk_url(settings: Settings) -> str:
    return f"{settings.normalized_public_base_url}/downloads/bilidrop.apk"


def _get_onboarding_guides(settings: Settings, db: Database) -> dict[str, str]:
    saved = db.get_state("onboarding_guides") or {}
    legacy_ios = db.get_state("ios_onboarding_config") or {}
    default_ios = settings.ios_shortcut_url.strip() or DEFAULT_IOS_SHORTCUT_URL
    web_tpl = str(saved.get("web_template") or "").strip() or DEFAULT_WEB_GUIDE_TEMPLATE
    ios_url = (
        str(saved.get("ios_shortcut_url") or legacy_ios.get("shortcut_url") or "").strip()
        or default_ios
    )
    ios_tpl = (
        str(saved.get("ios_template") or legacy_ios.get("template") or "").strip()
        or DEFAULT_IOS_GUIDE_TEMPLATE
    )
    android_url = str(saved.get("android_apk_url") or "").strip() or _default_apk_url(settings)
    android_tpl = str(saved.get("android_template") or "").strip() or DEFAULT_ANDROID_GUIDE_TEMPLATE
    return {
        "web_template": web_tpl,
        "ios_shortcut_url": ios_url,
        "ios_template": ios_tpl,
        "android_apk_url": android_url,
        "android_template": android_tpl,
    }


def _render_guide_text(
    template: str,
    *,
    shortcut_url: str,
    apk_url: str,
    bind_url: str,
    token: str,
    member_name: str,
    member_email: str,
) -> str:
    return (
        template.replace("{shortcut_url}", shortcut_url)
        .replace("{apk_url}", apk_url)
        .replace("{bind_url}", bind_url)
        .replace("{token}", token)
        .replace("{member_name}", member_name)
        .replace("{member_email}", member_email)
    )


def _state(request: Request) -> tuple[Settings, Database, BilibiliAuthManager, TaskWorker]:
    st = request.app.state
    return st.settings, st.db, st.bili_auth, st.worker


def require_admin(
    request: Request,
    bilidrop_admin: Optional[str] = Cookie(default=None),
    x_admin_password: Optional[str] = Header(default=None),
) -> None:
    settings, _, _, _ = _state(request)
    if not settings.admin_password:
        raise HTTPException(status_code=503, detail="服务端尚未配置 ADMIN_PASSWORD，请先在 .env 中设置管理员密码")
    if x_admin_password and hmac.compare_digest(x_admin_password, settings.admin_password):
        return
    if bilidrop_admin and verify_admin_session_cookie(bilidrop_admin, settings.admin_password):
        return
    raise HTTPException(status_code=401, detail="需要管理员登录")


def _build_member_setup_payload(
    settings: Settings,
    db: Database,
    member_name: str,
    member_email: str,
    plain_token: str,
) -> dict:
    base = settings.normalized_public_base_url
    submit_url = f"{base}/api/v1/submit"
    pwa_bind_url = f"{base}/share#token={quote(plain_token, safe='')}"
    guides = _get_onboarding_guides(settings, db)
    web_guide_text = _render_guide_text(
        guides["web_template"],
        shortcut_url=guides["ios_shortcut_url"],
        apk_url=guides["android_apk_url"],
        bind_url=pwa_bind_url,
        token=plain_token,
        member_name=member_name,
        member_email=member_email,
    )
    ios_guide_text = _render_guide_text(
        guides["ios_template"],
        shortcut_url=guides["ios_shortcut_url"],
        apk_url=guides["android_apk_url"],
        bind_url=pwa_bind_url,
        token=plain_token,
        member_name=member_name,
        member_email=member_email,
    )
    android_guide_text = _render_guide_text(
        guides["android_template"],
        shortcut_url=guides["ios_shortcut_url"],
        apk_url=guides["android_apk_url"],
        bind_url=pwa_bind_url,
        token=plain_token,
        member_name=member_name,
        member_email=member_email,
    )
    http_shortcuts_export = {
        "version": 80,
        "categories": [
            {
                "id": "bilidrop-cat",
                "name": "BiliDrop",
                "shortcuts": [
                    {
                        "id": f"bilidrop-{member_name}",
                        "name": "BiliDrop 研报投递",
                        "method": "POST",
                        "url": submit_url,
                        "requestBodyType": "custom_text",
                        "contentType": "application/json",
                        "bodyContent": '{"text": "{share_text}"}',
                        "headers": [
                            {"key": "Authorization", "value": f"Bearer {plain_token}"},
                        ],
                        "responseHandling": {
                            "uiType": "toast",
                            "successOutput": "response",
                        },
                    }
                ],
            }
        ],
    }
    return {
        "member_name": member_name,
        "member_email": member_email,
        "token": plain_token,
        "submit_url": submit_url,
        "pwa_bind_url": pwa_bind_url,
        "web_guide_template": guides["web_template"],
        "web_guide_text": web_guide_text,
        "ios_shortcut_url": guides["ios_shortcut_url"],
        "ios_guide_template": guides["ios_template"],
        "ios_guide_text": ios_guide_text,
        "android_apk_url": guides["android_apk_url"],
        "android_guide_template": guides["android_template"],
        "android_guide_text": android_guide_text,
        "ios_shortcut": {
            "url": submit_url,
            "method": "POST",
            "headers": {"Authorization": f"Bearer {plain_token}", "Content-Type": "application/json"},
            "json_body_example": {"text": "<快捷指令输入>"},
        },
        "http_shortcuts_json": http_shortcuts_export,
    }


@router.get("/admin")
def admin_page():
    return FileResponse(
        STATIC_DIR / "admin.html",
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@router.post("/api/admin/login")
def admin_login(body: AdminLoginRequest, request: Request, response: Response):
    settings, _, _, _ = _state(request)
    if not settings.admin_password:
        raise HTTPException(status_code=503, detail="服务端尚未配置 ADMIN_PASSWORD")
    if not hmac.compare_digest(body.password, settings.admin_password):
        raise HTTPException(status_code=401, detail="管理员密码错误")
    cookie_val = make_admin_session_cookie(settings.admin_password)
    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=cookie_val,
        httponly=True,
        samesite="lax",
        max_age=7 * 86400,
    )
    return {"ok": True}


@router.post("/api/admin/logout")
def admin_logout(response: Response):
    response.delete_cookie(ADMIN_COOKIE_NAME)
    return {"ok": True}


@router.get("/api/admin/me")
def admin_me(_: None = Depends(require_admin)):
    return {"authenticated": True}


# ---- Members CRUD -----------------------------------------------------------

def _serialize_member(m, stats_map: dict, today_map: dict) -> dict:
    return {
        "id": m.id,
        "name": m.name,
        "email": m.email,
        "token_hint": m.token_hint,
        "enabled": m.enabled,
        "credits_remaining": m.credits_remaining,
        "is_unlimited": m.credits_remaining < 0,
        "daily_limit": m.daily_limit,
        "daily_used": today_map.get(m.id, 0),
        "allow_force_refresh": m.allow_force_refresh,
        "note": m.note,
        "created_at": m.created_at,
        "reports_30d": stats_map.get(m.id, {}).get("reports_30d", 0),
        "cache_hits_30d": stats_map.get(m.id, {}).get("cache_hits_30d", 0),
        "cost_30d": stats_map.get(m.id, {}).get("cost_30d", 0.0),
    }


@router.get("/api/admin/members")
def list_members(request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    stats_map = db.member_30d_stats(days=30)
    today_map = db.member_today_counts()
    return {
        "members": [_serialize_member(m, stats_map, today_map) for m in db.list_members()]
    }


@router.post("/api/admin/members", status_code=201)
def create_member(body: CreateMemberRequest, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    member, plain_token = db.create_member(
        body.name,
        body.email,
        credits_remaining=body.credits_remaining,
        daily_limit=body.daily_limit,
        allow_force_refresh=body.allow_force_refresh,
        note=body.note,
    )
    return {
        "member": _serialize_member(member, {}, {}),
        "setup": _build_member_setup_payload(settings, db, member.name, member.email, plain_token),
    }


@router.patch("/api/admin/members/{member_id}")
def update_member(member_id: int, body: UpdateMemberRequest, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    updated = db.update_member(
        member_id,
        name=body.name,
        email=body.email,
        enabled=body.enabled,
        credits_remaining=body.credits_remaining,
        daily_limit=body.daily_limit,
        allow_force_refresh=body.allow_force_refresh,
        note=body.note,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="成员不存在")
    today_map = db.member_today_counts()
    stats_map = db.member_30d_stats(days=30)
    return {"member": _serialize_member(updated, stats_map, today_map)}


@router.post("/api/admin/members/{member_id}/credits")
def adjust_member_credits(member_id: int, body: AdjustCreditsRequest, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    if body.delta is None and body.set_credits is None:
        raise HTTPException(status_code=400, detail="请提供 delta 或 set_credits")
    updated = db.adjust_member_credits(member_id, delta=body.delta, set_credits=body.set_credits)
    if not updated:
        raise HTTPException(status_code=404, detail="成员不存在")
    today_map = db.member_today_counts()
    stats_map = db.member_30d_stats(days=30)
    return {"ok": True, "member": _serialize_member(updated, stats_map, today_map)}


@router.get("/api/admin/maintenance")
def get_maintenance_mode(request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    return db.get_maintenance_mode()


@router.put("/api/admin/maintenance")
def update_maintenance_mode(body: MaintenanceModeRequest, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    res = db.set_maintenance_mode(body.enabled, body.message)
    return {"ok": True, **res}


@router.post("/api/admin/members/{member_id}/reset-token")
def reset_member_token(member_id: int, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    res = db.reset_member_token(member_id)
    if not res:
        raise HTTPException(status_code=404, detail="成员不存在")
    member, plain_token = res
    return {
        "member": {
            "id": member.id,
            "name": member.name,
            "email": member.email,
            "token_hint": member.token_hint,
            "enabled": member.enabled,
        },
        "setup": _build_member_setup_payload(settings, db, member.name, member.email, plain_token),
    }


@router.get("/api/admin/members/{member_id}/setup")
def get_member_setup(member_id: int, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    member = db.get_member(member_id)
    if not member:
        raise HTTPException(status_code=404, detail="成员不存在")
    plain = decrypt_value(member.token_encrypted, settings.secrets_dir)
    if not plain:
        raise HTTPException(status_code=409, detail="无法解密旧 Token，请先点击重置 Token")
    return _build_member_setup_payload(settings, db, member.name, member.email, plain)


@router.get("/api/admin/onboarding-guides")
def get_onboarding_guides(request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    guides = _get_onboarding_guides(settings, db)
    default_ios = settings.ios_shortcut_url.strip() or DEFAULT_IOS_SHORTCUT_URL
    return {
        **guides,
        "default_web_template": DEFAULT_WEB_GUIDE_TEMPLATE,
        "default_ios_shortcut_url": default_ios,
        "default_ios_template": DEFAULT_IOS_GUIDE_TEMPLATE,
        "default_android_apk_url": _default_apk_url(settings),
        "default_android_template": DEFAULT_ANDROID_GUIDE_TEMPLATE,
    }


@router.put("/api/admin/onboarding-guides")
def update_onboarding_guides(body: UpdateOnboardingGuidesRequest, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    cur = _get_onboarding_guides(settings, db)
    default_ios = settings.ios_shortcut_url.strip() or DEFAULT_IOS_SHORTCUT_URL
    if body.reset_default:
        if body.platform in ("all", "web"):
            cur["web_template"] = DEFAULT_WEB_GUIDE_TEMPLATE
        if body.platform in ("all", "ios"):
            cur["ios_shortcut_url"] = default_ios
            cur["ios_template"] = DEFAULT_IOS_GUIDE_TEMPLATE
        if body.platform in ("all", "android"):
            cur["android_apk_url"] = _default_apk_url(settings)
            cur["android_template"] = DEFAULT_ANDROID_GUIDE_TEMPLATE
    else:
        if body.web_template is not None and body.web_template.strip():
            cur["web_template"] = body.web_template.strip()
        if body.ios_shortcut_url is not None and body.ios_shortcut_url.strip():
            cur["ios_shortcut_url"] = body.ios_shortcut_url.strip()
        if body.ios_template is not None and body.ios_template.strip():
            cur["ios_template"] = body.ios_template.strip()
        if body.android_apk_url is not None and body.android_apk_url.strip():
            cur["android_apk_url"] = body.android_apk_url.strip()
        if body.android_template is not None and body.android_template.strip():
            cur["android_template"] = body.android_template.strip()
    db.set_state("onboarding_guides", cur)
    return {"ok": True, **cur}


@router.get("/api/admin/ios-guide")
def get_ios_guide(request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    guides = _get_onboarding_guides(settings, db)
    return {
        "shortcut_url": guides["ios_shortcut_url"],
        "template": guides["ios_template"],
        "default_shortcut_url": DEFAULT_IOS_SHORTCUT_URL,
        "default_template": DEFAULT_IOS_GUIDE_TEMPLATE,
    }


@router.put("/api/admin/ios-guide")
def update_ios_guide(body: UpdateIosGuideRequest, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    cur = _get_onboarding_guides(settings, db)
    if body.reset_default:
        cur["ios_shortcut_url"] = DEFAULT_IOS_SHORTCUT_URL
        cur["ios_template"] = DEFAULT_IOS_GUIDE_TEMPLATE
    else:
        if body.shortcut_url.strip():
            cur["ios_shortcut_url"] = body.shortcut_url.strip()
        if body.template.strip():
            cur["ios_template"] = body.template.strip()
    db.set_state("onboarding_guides", cur)
    return {"ok": True, "shortcut_url": cur["ios_shortcut_url"], "template": cur["ios_template"]}


@router.delete("/api/admin/members/{member_id}")
def delete_member(member_id: int, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    if not db.delete_member(member_id):
        raise HTTPException(status_code=404, detail="成员不存在")
    return {"ok": True}


# ---- Bilibili Auth & Cookie Auto-Refresh ------------------------------------

@router.get("/api/admin/bili/status")
def bili_status(request: Request, _: None = Depends(require_admin)):
    _, _, bili_auth, _ = _state(request)
    return bili_auth.check_login()


@router.post("/api/admin/bili/qr/start")
def bili_qr_start(request: Request, _: None = Depends(require_admin)):
    _, _, bili_auth, _ = _state(request)
    try:
        return bili_auth.qr_start()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/admin/bili/qr/poll")
def bili_qr_poll(token: str, request: Request, _: None = Depends(require_admin)):
    _, _, bili_auth, _ = _state(request)
    try:
        return bili_auth.qr_poll(token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/admin/bili/refresh")
def bili_refresh(request: Request, _: None = Depends(require_admin)):
    _, _, bili_auth, _ = _state(request)
    return bili_auth.maybe_refresh_cookie(force=True)


@router.post("/api/admin/bili/logout")
def bili_logout(request: Request, _: None = Depends(require_admin)):
    _, _, bili_auth, _ = _state(request)
    bili_auth.clear_session()
    return {"ok": True}


# ---- Tasks, Reports & Stats -------------------------------------------------

def _task_trace_file(settings: Settings, task) -> Optional[Path]:
    if not task.platform or not task.canonical_id:
        return None
    p = settings.cache_dir / f"{task.platform}_{task.canonical_id}_p{task.part}" / "agent_trace.jsonl"
    return p if p.is_file() else None


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def _cache_storage_status(settings: Settings, db: Database) -> dict:
    now = time.time()
    cache_root = settings.cache_dir.resolve()
    rows = db.list_all_caches()
    expired_dirs: set[Path] = set()
    active_dirs: set[Path] = set()
    expired_count = 0
    for row in rows:
        d = (cache_root / f"{row.platform}_{row.canonical_id}_p{row.part}").resolve()
        if not d.is_relative_to(cache_root):
            continue
        if row.expires_at <= now:
            expired_count += 1
            expired_dirs.add(d)
        else:
            active_dirs.add(d)

    total_bytes = _dir_size_bytes(cache_root)
    expired_bytes = 0
    orphan_dirs = 0
    if cache_root.is_dir():
        for entry in cache_root.iterdir():
            resolved = entry.resolve()
            if resolved in expired_dirs:
                expired_bytes += _dir_size_bytes(resolved)
            elif resolved not in active_dirs and entry.is_dir():
                orphan_dirs += 1
                expired_bytes += _dir_size_bytes(resolved)

    return {
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "item_count": len(rows),
        "expired_count": expired_count + orphan_dirs,
        "expired_bytes": expired_bytes,
        "expired_mb": round(expired_bytes / (1024 * 1024), 2),
        "ttl_days": settings.cache_ttl_days,
        "reference_limit_mb": 1024,
    }


@router.get("/api/admin/tasks")
def list_tasks(request: Request, limit: int = 50, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    tasks = db.list_tasks(limit=max(1, min(200, limit)))
    costs = db.task_costs_by_ids([t.id for t in tasks])
    return {
        "tasks": [
            {
                "id": t.id,
                "member_id": t.member_id,
                "member_name": t.member_name,
                "member_email": t.member_email,
                "platform": t.platform,
                "canonical_id": t.canonical_id,
                "part": t.part,
                "canonical_url": t.canonical_url,
                "title": t.title or t.raw_input[:60],
                "status": t.status,
                "cache_hit": t.cache_hit,
                "cache_id": t.cache_id,
                "retry_count": t.retry_count,
                "error_message": t.error_message,
                "progress": t.progress,
                "has_trace": bool(_task_trace_file(settings, t) or t.progress),
                "cost_cny": costs.get(t.id, 0.0),
                "created_at": t.created_at,
                "started_at": t.started_at,
                "finished_at": t.finished_at,
                **estimate_task_progress(t),
            }
            for t in tasks
        ]
    }


@router.get("/api/admin/tasks/{task_id}/trace")
def get_task_trace(task_id: str, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    bjt = timezone(timedelta(hours=8))
    secrets = settings.secret_values()
    events: list[dict] = []

    def _fmt_ts(ts_val: float) -> str:
        if not ts_val:
            return "-"
        try:
            return datetime.fromtimestamp(float(ts_val), tz=bjt).strftime("%H:%M:%S")
        except Exception:
            return "-"

    for idx, step in enumerate(task.progress or []):
        st = str(step.get("stage") or "step")
        detail = redact_secrets(str(step.get("detail") or ""), secrets)
        at = float(step.get("at") or 0.0)
        events.append(
            {
                "source": "pipeline",
                "step": f"阶段 · {st}",
                "time": _fmt_ts(at),
                "duration": "",
                "detail": detail or st,
            }
        )

    trace_file = _task_trace_file(settings, task)
    agent_events: list[dict] = []
    if trace_file is not None:
        try:
            for line in trace_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ev_type = str(rec.get("event") or rec.get("type") or "trace")
                ts_val = float(rec.get("ts") or rec.get("at") or 0.0)
                dur_ms = int(rec.get("duration_ms") or 0)
                dur_str = f"{dur_ms / 1000:.1f}s" if dur_ms >= 100 else (f"{dur_ms}ms" if dur_ms > 0 else "")
                step_num = rec.get("step")

                if ev_type == "llm_turn":
                    tools_called = rec.get("tool_calls") or []
                    t_names = ", ".join(str(x) for x in tools_called) if tools_called else "文本收口"
                    pt = int(rec.get("prompt_tokens") or 0)
                    ht = int(rec.get("cache_hit_tokens") or 0)
                    ct = int(rec.get("completion_tokens") or 0)
                    detail = f"工具调用：{t_names}（输入 {pt:,} / 缓存命中 {ht:,} / 输出 {ct:,}）"
                    label = f"Agent 第 {step_num} 步思考" if step_num else "Agent 思考"
                elif ev_type == "tool_call":
                    tname = str(rec.get("tool") or rec.get("name") or "tool")
                    ok = rec.get("ok", True)
                    preview = str(rec.get("summary") or rec.get("output_preview") or rec.get("error") or "")
                    detail = f"{'通过' if ok else '拦截/提示'} · {preview[:220]}" if preview else ("执行完成" if ok else "执行拦截")
                    label = f"工具 · {tname}"
                else:
                    summary_txt = str(rec.get("summary") or rec.get("detail") or rec.get("end_reason") or "")
                    detail = summary_txt[:220] if summary_txt else ev_type
                    label = f"Harness · {ev_type}"

                agent_events.append(
                    {
                        "source": "agent",
                        "step": label,
                        "time": _fmt_ts(ts_val),
                        "duration": dur_str,
                        "detail": redact_secrets(detail, secrets),
                    }
                )
        except OSError:
            pass

    cost = db.task_costs_by_ids([task.id]).get(task.id, 0.0)
    return {
        "task": {
            "id": task.id,
            "title": task.title or task.raw_input[:60],
            "canonical_id": task.canonical_id,
            "member_name": task.member_name,
            "status": task.status,
            "cache_hit": task.cache_hit,
            "cost_cny": cost,
            "error_message": task.error_message,
        },
        "events": agent_events if agent_events else events,
        "pipeline_events": events,
        "agent_events": agent_events,
    }


@router.get("/api/admin/analytics")
def admin_analytics(
    request: Request,
    days: int = 30,
    member_id: Optional[int] = None,
    category: str = "all",
    refresh_balance: bool = False,
    _: None = Depends(require_admin),
):
    settings, db, _, _ = _state(request)
    balance = fetch_deepseek_balance(
        settings.llm_base_url,
        settings.llm_api_key,
        force=refresh_balance,
    )
    analytics = db.usage_analytics(
        days=max(1, min(365, days)),
        member_id=member_id,
        category=category,
    )
    return {
        "balance": balance,
        "low_balance_threshold_cny": settings.low_balance_threshold_cny,
        "pricing_period": current_pricing_period(),
        **analytics,
    }


@router.get("/api/admin/usage/export.csv")
def export_usage_csv(
    request: Request,
    days: int = 30,
    member_id: Optional[int] = None,
    category: str = "all",
    _: None = Depends(require_admin),
):
    _, db, _, _ = _state(request)
    rows = db.usage_export_rows(days=max(1, min(365, days)), member_id=member_id, category=category)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "时间(GMT+8)",
            "成员",
            "任务ID",
            "视频ID",
            "视频标题",
            "调用类型",
            "阶段",
            "模型",
            "输入Tokens",
            "缓存命中Tokens",
            "输出Tokens",
            "音频秒数",
            "耗时(ms)",
            "费用(CNY)",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["time_bjt"],
                r["member"],
                r["task_id"],
                r["bvid"],
                r["title"],
                r["category"],
                r["stage"],
                r["model"],
                r["prompt_tokens"],
                r["cache_hit_tokens"],
                r["completion_tokens"],
                r["audio_seconds"],
                r["duration_ms"],
                f"{r['cost_cny']:.4f}",
            ]
        )
    filename = f"bilidrop_usage_{max(1, min(365, days))}d.csv"
    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/admin/cache/status")
def cache_status(request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    return _cache_storage_status(settings, db)


@router.post("/api/admin/cache/clean")
def clean_cache(body: CleanCacheRequest, request: Request, _: None = Depends(require_admin)):
    settings, db, _, _ = _state(request)
    now = time.time()
    cache_root = settings.cache_dir.resolve()
    rows = db.list_all_caches()
    before_bytes = _dir_size_bytes(cache_root)

    ids_to_delete: list[int] = []
    dirs_to_delete: set[Path] = set()
    active_dirs: set[Path] = set()

    for row in rows:
        d = (cache_root / f"{row.platform}_{row.canonical_id}_p{row.part}").resolve()
        if not d.is_relative_to(cache_root):
            continue
        if body.mode == "all" or row.expires_at <= now:
            ids_to_delete.append(row.id)
            dirs_to_delete.add(d)
        else:
            active_dirs.add(d)

    if cache_root.is_dir():
        for entry in cache_root.iterdir():
            resolved = entry.resolve()
            if not resolved.is_relative_to(cache_root):
                continue
            if body.mode == "all":
                dirs_to_delete.add(resolved)
            elif entry.is_dir() and resolved not in active_dirs:
                dirs_to_delete.add(resolved)

    removed_dirs = 0
    for target in dirs_to_delete:
        try:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                removed_dirs += 1
            elif target.is_file():
                target.unlink(missing_ok=True)
                removed_dirs += 1
        except OSError:
            pass

    removed_rows = db.delete_cache_rows(ids_to_delete)
    after_status = _cache_storage_status(settings, db)
    freed_bytes = max(0, before_bytes - int(after_status["total_bytes"]))
    return {
        "ok": True,
        "mode": body.mode,
        "removed_rows": removed_rows,
        "removed_dirs": removed_dirs,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "cache": after_status,
    }


@router.post("/api/admin/tasks/{task_id}/retry")
def retry_task(task_id: str, body: RetryTaskRequest, request: Request, _: None = Depends(require_admin)):
    _, db, _, worker = _state(request)
    task = db.requeue_task(task_id, force_refresh=body.force_refresh)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    worker.wake()
    return {"ok": True, "task_id": task.id, "status": task.status}


@router.get("/api/admin/reports/{cache_id}/preview")
def preview_report(cache_id: int, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    cache = db.get_cache_by_id(cache_id)
    if not cache or not cache.html_path or not Path(cache.html_path).is_file():
        raise HTTPException(status_code=404, detail="研报预览文件不存在或已过期")
    return HTMLResponse(Path(cache.html_path).read_text(encoding="utf-8"))


@router.get("/api/admin/reports/{cache_id}/archive")
def download_archive(cache_id: int, request: Request, _: None = Depends(require_admin)):
    _, db, _, _ = _state(request)
    cache = db.get_cache_by_id(cache_id)
    if not cache or not cache.archive_zip_path or not Path(cache.archive_zip_path).is_file():
        raise HTTPException(status_code=404, detail="原始归档附件不存在")
    p = Path(cache.archive_zip_path)
    return FileResponse(p, media_type="application/zip", filename=p.name)


@router.get("/api/admin/stats")
def admin_stats(
    request: Request,
    days: int = 30,
    refresh_balance: bool = False,
    _: None = Depends(require_admin),
):
    settings, db, _, _ = _state(request)
    balance = fetch_deepseek_balance(
        settings.llm_base_url,
        settings.llm_api_key,
        force=refresh_balance,
    )
    return {
        "usage": db.usage_summary(days=max(1, min(365, days))),
        "balance": balance,
        "pricing_period": current_pricing_period(),
        "queued": db.count_queued_tasks(),
        "config": {
            "public_base_url": settings.normalized_public_base_url,
            "llm_deep_model": settings.llm_deep_model,
            "llm_brief_model": settings.llm_brief_model,
            "report_mode": settings.report_mode,
            "agent_max_steps": settings.agent_max_steps,
            "agent_max_web_searches": settings.agent_max_web_searches if settings.agent_web_search_enabled else 0,
            "cache_ttl_days": settings.cache_ttl_days,
            "low_balance_threshold_cny": settings.low_balance_threshold_cny,
            "asr_dialect": settings.asr_dialect,
            "smtp_host": settings.smtp_host,
            "smtp_configured": bool(settings.smtp_user and settings.smtp_password),
            "llm_configured": bool(settings.llm_api_key),
        },
    }
