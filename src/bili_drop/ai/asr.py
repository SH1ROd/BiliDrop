"""AI speech-to-text (ASR) adapters: DeepSeek `/v1/tools/asr` & OpenAI-compatible `/audio/transcriptions`."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from ..config import Settings


@dataclass(frozen=True)
class ASRResult:
    text: str
    provider: str
    model: str
    duration_ms: int


class ASRError(RuntimeError):
    """Raised when remote ASR transcription fails."""


def transcribe_wav_bytes(
    wav_bytes: bytes,
    settings: Settings,
    *,
    prompt: str = "",
) -> ASRResult:
    """Transcribe a single 16kHz mono 16-bit WAV chunk using the configured ASR dialect."""
    api_key = settings.effective_asr_api_key
    if not api_key:
        raise ASRError("未配置 ASR / DeepSeek API Key，无法执行无字幕语音转写")

    dialect = (settings.asr_dialect or "deepseek").strip().lower()
    base_url = settings.asr_base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}"}
    t0 = time.monotonic()

    try:
        with httpx.Client(timeout=settings.asr_timeout_seconds, follow_redirects=False) as client:
            if dialect == "deepseek":
                resp = client.post(
                    f"{base_url}/v1/tools/asr",
                    headers=headers,
                    files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                )
            elif dialect == "openai":
                data: dict[str, str] = {"model": settings.asr_model}
                if prompt:
                    data["prompt"] = prompt
                resp = client.post(
                    f"{base_url}/audio/transcriptions",
                    headers=headers,
                    data=data,
                    files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                )
            else:
                raise ASRError(f"不支持的 ASR 方言：{dialect}")
    except httpx.HTTPError as exc:
        raise ASRError(f"ASR 网络请求失败：{type(exc).__name__}: {exc}") from exc

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code != 200:
        detail = resp.text[:240].replace("\n", " ")
        raise ASRError(f"ASR 服务返回错误 HTTP {resp.status_code}: {detail}")

    try:
        payload = resp.json()
    except Exception as exc:
        raise ASRError("ASR 响应不是合法 JSON") from exc

    text = str(payload.get("text") or "").strip()
    return ASRResult(text=text, provider=dialect, model=settings.asr_model, duration_ms=elapsed_ms)
