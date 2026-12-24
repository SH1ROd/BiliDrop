"""DeepSeek official account balance client (`GET /user/balance`) and peak/off-peak RMB cost estimator.

Official rate card (`api-docs.deepseek.com`, RMB per 1M tokens unless noted):
- Peak hours: Beijing Time (UTC+8) Mon-Fri 09:00-12:00 & 14:00-18:00
- Off-peak hours: all other hours & weekends (50% of peak price)
- `deepseek-flash`:
    - Input (cache hit):  0.02 CNY (off-peak) / 0.04 CNY (peak)
    - Input (cache miss): 1.00 CNY (off-peak) / 2.00 CNY (peak)
    - Output:             4.00 CNY (off-peak) / 8.00 CNY (peak)
- Direct Search API (`/v1/tools/search`): 5.00 CNY / 1,000 calls (0.005 CNY/call)
- ASR API (`/v1/tools/asr`): 0.39 CNY / hour audio (promotional 50% rate)
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

try:
    from zoneinfo import ZoneInfo

    _BJT = ZoneInfo("Asia/Shanghai")
except Exception:
    _BJT = timezone(timedelta(hours=8))

# Off-peak RMB rates per 1M tokens: (cache_hit, cache_miss, output); peak is 2x.
_MODEL_OFFPEAK_RATES: dict[str, tuple[float, float, float]] = {
    "deepseek-flash": (0.02, 1.00, 4.00),
    "deepseek-chat": (0.20, 2.00, 3.00),
    "deepseek-reasoner": (0.20, 2.00, 3.00),
    "deepseek-v4-pro": (0.20, 2.00, 8.00),
}

SEARCH_COST_PER_CALL_CNY = 0.005  # 5 CNY / 1,000 calls
ASR_COST_PER_HOUR_CNY = 0.39      # 0.39 CNY / hour audio

_BALANCE_CACHE_TTL_SEC = 60.0
_balance_lock = threading.Lock()
_balance_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def is_deepseek_peak_time(ts: Optional[float] = None) -> bool:
    """Return True if `ts` falls in DeepSeek Beijing Time peak hours (Mon-Fri 09-12, 14-18)."""
    dt = datetime.fromtimestamp(time.time() if ts is None else float(ts), tz=_BJT)
    if dt.weekday() >= 5:  # Saturday / Sunday -> off-peak
        return False
    return (9 <= dt.hour < 12) or (14 <= dt.hour < 18)


def current_pricing_period(ts: Optional[float] = None) -> dict[str, Any]:
    peak = is_deepseek_peak_time(ts)
    return {
        "is_peak": peak,
        "mode": "peak" if peak else "off_peak",
        "label": "高峰时段（标准价）" if peak else "空闲时段（5折优惠）",
        "multiplier": 2.0 if peak else 1.0,
    }


def beijing_today_start_ts(now: Optional[float] = None) -> float:
    dt = datetime.fromtimestamp(time.time() if now is None else float(now), tz=_BJT)
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp()


def estimate_usage_cost_cny(
    *,
    stage: str = "",
    model: str = "",
    prompt_tokens: int = 0,
    cache_hit_tokens: int = 0,
    completion_tokens: int = 0,
    audio_seconds: float = 0.0,
    ts: Optional[float] = None,
) -> float:
    """Calculate RMB cost for a single usage log entry using DeepSeek's official pricing."""
    st = (stage or "").lower()
    m = (model or "").lower()

    if st == "asr" or audio_seconds > 0:
        return round((max(0.0, float(audio_seconds)) / 3600.0) * ASR_COST_PER_HOUR_CNY, 6)

    if st.startswith("web_search") or "search" in m:
        return SEARCH_COST_PER_CALL_CNY

    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    if pt == 0 and ct == 0:
        return 0.0

    hit = max(0, min(pt, int(cache_hit_tokens or 0)))
    miss = max(0, pt - hit)

    rate_key = "deepseek-flash"
    for k in _MODEL_OFFPEAK_RATES:
        if k in m:
            rate_key = k
            break
    r_hit, r_miss, r_out = _MODEL_OFFPEAK_RATES[rate_key]
    mult = 2.0 if is_deepseek_peak_time(ts) else 1.0

    cost = ((hit * r_hit + miss * r_miss + ct * r_out) / 1_000_000.0) * mult
    return round(cost, 6)


def fetch_deepseek_balance(
    base_url: str,
    api_key: str,
    *,
    force: bool = False,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Query DeepSeek official `GET /user/balance` with a 60s in-memory cache."""
    if not api_key:
        return {"ok": False, "available": False, "error": "未配置 API Key"}
    root = (base_url or "https://api.deepseek.com").strip().rstrip("/")
    if "deepseek.com" not in root.lower():
        return {"ok": False, "available": False, "error": "非 DeepSeek 官方接口，不支持自动查余额"}

    cache_key = f"{root}:{len(api_key)}:{api_key[-4:]}"
    now = time.time()
    if not force:
        with _balance_lock:
            cached = _balance_cache.get(cache_key)
            if cached and (now - cached[0]) < _BALANCE_CACHE_TTL_SEC:
                return dict(cached[1])

    url = f"{root}/user/balance"
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.get(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            )
        if resp.status_code != 200:
            return {"ok": False, "available": False, "error": f"余额接口返回 HTTP {resp.status_code}"}
        data = resp.json()
        infos = data.get("balance_infos") or []
        picked = next((b for b in infos if str(b.get("currency") or "").upper() == "CNY"), infos[0] if infos else None)
        if not picked:
            return {"ok": False, "available": False, "error": "未返回余额明细"}
        result = {
            "ok": True,
            "available": True,
            "is_available": bool(data.get("is_available", True)),
            "currency": str(picked.get("currency") or "CNY"),
            "total_balance": float(picked.get("total_balance") or 0.0),
            "topped_up_balance": float(picked.get("topped_up_balance") or 0.0),
            "granted_balance": float(picked.get("granted_balance") or 0.0),
            "fetched_at": round(now, 1),
            "error": "",
        }
        with _balance_lock:
            _balance_cache[cache_key] = (now, result)
        return dict(result)
    except Exception as exc:
        return {"ok": False, "available": False, "error": f"查询余额失败：{type(exc).__name__}"}
