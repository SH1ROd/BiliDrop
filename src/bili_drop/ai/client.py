"""OpenAI-compatible Chat Completions client (DeepSeek Flash thinking + vision supported)."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import httpx


class LLMError(RuntimeError):
    """Raised when an LLM request fails."""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    cache_hit_tokens: int = 0


def encode_image_data_uri(image_path: Path) -> str:
    raw = Path(image_path).read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_text: str,
    image_paths: Optional[list[Path]] = None,
    thinking: Optional[bool] = None,
    json_mode: bool = False,
    timeout: float = 180.0,
    temperature: Optional[float] = None,
) -> LLMResponse:
    """Invoke POST `{base_url}/chat/completions` with optional vision images and DeepSeek thinking switch."""
    if not api_key:
        raise LLMError("未配置 DEEPSEEK_API_KEY / LLM_API_KEY，无法调用 AI 模型")

    url = base_url.rstrip("/") + "/chat/completions"
    if image_paths:
        content: Any = [{"type": "text", "text": user_text}]
        for img_path in image_paths:
            if Path(img_path).is_file():
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": encode_image_data_uri(Path(img_path))},
                    }
                )
    else:
        content = user_text

    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": content})

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    if thinking is not None:
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if temperature is not None and not thinking:
        body["temperature"] = temperature

    t0 = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.post(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
    except httpx.HTTPError as exc:
        raise LLMError(f"LLM 请求失败：{type(exc).__name__}: {exc}") from exc

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code != 200:
        detail = resp.text[:300].replace("\n", " ")
        raise LLMError(f"LLM 返回错误 HTTP {resp.status_code}: {detail}")

    try:
        data = resp.json()
    except Exception as exc:
        raise LLMError("LLM 返回内容不是合法 JSON") from exc

    if data.get("error"):
        raise LLMError(f"LLM 接口报错：{data['error']}")

    choices = data.get("choices") or []
    if not choices:
        raise LLMError("LLM 响应缺少 choices")
    msg = choices[0].get("message") or {}
    text = msg.get("content") or ""
    if isinstance(text, list):
        text = "".join(str(p.get("text") or "") for p in text if isinstance(p, dict))
    text = str(text).strip()
    if not text:
        raise LLMError("LLM 返回内容为空")

    usage = data.get("usage") or {}
    cache_hit = int(
        usage.get("prompt_cache_hit_tokens")
        or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        or 0
    )
    provider = base_url.split("//", 1)[-1].split("/", 1)[0]
    return LLMResponse(
        text=text,
        model=model,
        provider=provider,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        duration_ms=elapsed_ms,
        cache_hit_tokens=cache_hit,
    )
