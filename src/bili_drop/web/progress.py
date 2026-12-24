"""Stage-aware progress percentage & ETA estimation shared across Web UI and Android companion notifications."""

from __future__ import annotations

import re
import time
from typing import Any, Optional

from ..models import TaskRecord

_AGENT_STEP_RE = re.compile(r"第\s*(\d+)\s*/\s*(\d+)\s*步")


def estimate_task_progress(
    task: TaskRecord,
    *,
    queued_ahead: int = 0,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Compute realistic progress percentage, elapsed seconds, and ETA for a task."""
    ts_now = time.time() if now is None else float(now)
    anchor = task.started_at or task.created_at or ts_now
    if task.status in ("done", "failed") and task.finished_at:
        elapsed = max(0, int(round(task.finished_at - anchor)))
    else:
        elapsed = max(0, int(round(ts_now - anchor)))

    last_detail = ""
    if task.progress:
        last_detail = str(task.progress[-1].get("detail") or "").strip()

    status = (task.status or "queued").lower()

    if status == "done":
        return {
            "progress_pct": 100,
            "eta_seconds": 0,
            "elapsed_seconds": elapsed,
            "stage_label": "缓存命中 · 已秒发邮箱" if task.cache_hit else "研报已送达邮箱",
            "stage_detail": last_detail or "已完成邮件投递",
            "phase_index": 3,
        }

    if status == "failed":
        return {
            "progress_pct": 100,
            "eta_seconds": 0,
            "elapsed_seconds": elapsed,
            "stage_label": "处理未完成",
            "stage_detail": task.error_message or last_detail or "任务执行失败",
            "phase_index": -1,
        }

    if status == "queued":
        eta = 110 + max(0, queued_ahead) * 120
        return {
            "progress_pct": 5,
            "eta_seconds": eta,
            "elapsed_seconds": elapsed,
            "stage_label": f"队列等待中（前方 {queued_ahead} 条）" if queued_ahead > 0 else "已入队 · 即将开始",
            "stage_detail": last_detail or "NAS 单并发保护排队中",
            "phase_index": 0,
        }

    if status == "extracting":
        low = last_detail.lower()
        if "asr" in low or "转写" in last_detail or "音轨" in last_detail:
            pct, base_eta = 24, 145
            label = "无字幕兜底 · 语音转写中"
        elif "关键帧" in last_detail:
            pct, base_eta = 32, 95
            label = "抽取关键帧画面"
        elif "评论" in last_detail or "弹幕" in last_detail:
            pct, base_eta = 22, 108
            label = "采集评论与弹幕波峰"
        else:
            pct, base_eta = 14, 118
            label = "解析视频与字幕"
        # Smoothly decay ETA with elapsed while keeping a realistic floor
        eta = max(25, base_eta - min(elapsed, 40))
        return {
            "progress_pct": pct,
            "eta_seconds": eta,
            "elapsed_seconds": elapsed,
            "stage_label": label,
            "stage_detail": last_detail or "正在提取五维资料",
            "phase_index": 0,
        }

    if status in ("agent_running", "summarizing_deep", "summarizing_brief"):
        m = _AGENT_STEP_RE.search(last_detail)
        if m:
            cur_step = max(1, int(m.group(1)))
            max_steps = max(cur_step, int(m.group(2)))
            # Typical completed runs take 3~5 steps; map smoothly from 42% -> 84%
            frac = min(1.0, cur_step / max(3.5, float(max_steps) * 0.78))
            pct = int(round(38 + frac * 46))
            rem_steps = max(1, min(max_steps - cur_step + 1, 4))
            eta = max(16, rem_steps * 24)
            label = f"Agent 深度研读（第 {cur_step}/{max_steps} 步）"
        elif status == "summarizing_brief":
            pct, eta = 80, 22
            label = "提炼 3 分钟速览"
        else:
            pct, eta = 46, 78
            label = "Agent 深度思考与核查"
        return {
            "progress_pct": min(85, pct),
            "eta_seconds": eta,
            "elapsed_seconds": elapsed,
            "stage_label": label,
            "stage_detail": last_detail or "AI 研报引擎正在深度推理与核查",
            "phase_index": 1,
        }

    if status == "rendering":
        return {
            "progress_pct": 90,
            "eta_seconds": 14,
            "elapsed_seconds": elapsed,
            "stage_label": "生成高清导图与打包附件",
            "stage_detail": last_detail or "正在生成 1800px 思源黑体 PNG 导图",
            "phase_index": 2,
        }

    if status == "sending":
        return {
            "progress_pct": 96,
            "eta_seconds": 4,
            "elapsed_seconds": elapsed,
            "stage_label": "正在投递邮件",
            "stage_detail": last_detail or "通过 SMTP 发送研报与归档附件",
            "phase_index": 3,
        }

    return {
        "progress_pct": 50,
        "eta_seconds": 45,
        "elapsed_seconds": elapsed,
        "stage_label": f"处理中（{status}）",
        "stage_detail": last_detail or "后台持续处理中",
        "phase_index": 1,
    }
