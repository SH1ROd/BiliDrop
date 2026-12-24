"""Lightweight Python DeepSeek Agent Harness ported from `deepseek-ai/deepseek-harness`.

Architectural patterns directly extracted from upstream `archive/deepseek-harness`:
1. `packages/core/agent-loop/src/agent.ts`:
   - Event-sourced `SessionTrace` (`turn/start`, `step/start`, `assistant/message`,
     `tool/call`, `tool/result`, `step/end`, `turn/end`) persisted as JSONL.
   - Bounded step loop (`max_steps`), soft wrap-up nudge on the final step,
     and `ToolCallRecovery` guaranteeing every `tool_call` gets a paired `tool` result.
2. `packages/core/tools/src/batch.ts` & `pipeline.ts`:
   - Concurrency-safe tool calls run in parallel (`ThreadPoolExecutor`) while exclusive
     tools (such as `submit_report`) act as a barrier; results ALWAYS commit in model order.
   - `ctx.conclude_turn()` lets a terminal tool conclude the turn immediately on success
     without wasting an extra LLM round-trip.
   - `ctx.defer_context()` allows tools to attach follow-up context (text or vision images)
     into the next step.
3. `packages/llm/llm/src/retry-policy.ts`:
   - Bounded exponential backoff with symmetric jitter for transient failure codes
     (`RATE_LIMIT`, `SERVER`, `TIMEOUT`, `TRANSPORT`, `EMPTY_RESPONSE`).
4. `packages/llm/llm-deepseek/src/serialize.ts` + DeepSeek Chat Completions spec:
   - History invariant check (unique `tool_call_id`, every `tool_call` matched by a `tool` result).
   - Preserves DeepSeek `reasoning_content` across multi-turn tool calls within a reasoning chain
     and strips stale `reasoning_content` on new user turns.
"""

from __future__ import annotations

import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from ..security import redact_secrets
from .client import encode_image_data_uri

RETRYABLE_ERROR_CODES = frozenset(
    {"RATE_LIMIT", "SERVER", "TIMEOUT", "TRANSPORT", "EMPTY_RESPONSE", "INVALID_TOOL_ARGUMENTS"}
)


class HarnessLLMError(RuntimeError):
    """Structured LLM failure mirroring upstream `LlmError` with stable failure codes."""

    def __init__(self, message: str, code: str = "UNKNOWN", status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class RetryPolicy:
    """Ported from `packages/llm/llm/src/retry-policy.ts`."""

    max_retries: int = 3
    initial_delay_ms: int = 500
    max_delay_ms: int = 10_000
    jitter_ratio: float = 0.1
    retryable_codes: frozenset[str] = RETRYABLE_ERROR_CODES

    def delay_seconds(self, attempt: int) -> float:
        base_ms = min(self.max_delay_ms, self.initial_delay_ms * (2 ** max(0, attempt)))
        jitter = 1.0 + random.uniform(-self.jitter_ratio, self.jitter_ratio)
        return max(0.05, (base_ms * jitter) / 1000.0)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments_raw: str


@dataclass(frozen=True)
class AssistantTurn:
    content: str
    reasoning_content: Optional[str]
    tool_calls: list[ToolCall]
    finish_reason: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    cache_hit_tokens: int = 0


@dataclass
class ToolOutcome:
    """Structured tool return value converted into a `role: tool` message."""

    content: str
    is_error: bool = False
    error_code: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolRunContext:
    """Per-call execution context ported from `packages/core/tools/src/pipeline.ts`."""

    call_id: str
    tool_name: str
    step: int
    _concluded: bool = False
    _deferred_texts: list[str] = field(default_factory=list)
    _deferred_images: list[tuple[str, Path]] = field(default_factory=list)

    def conclude_turn(self) -> None:
        """Signal the harness loop to conclude cleanly right after this tool batch commits."""
        self._concluded = True

    def defer_context(self, text: str) -> None:
        """Append follow-up text into the next step's user message."""
        if text:
            self._deferred_texts.append(text)

    def defer_image(self, label: str, image_path: Path) -> None:
        """Attach a local image (with label) into the next step's user message."""
        if Path(image_path).is_file():
            self._deferred_images.append((label, Path(image_path)))


@dataclass(frozen=True)
class ToolDefinition:
    """Tool registration mirroring upstream `ToolDefinition`."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any], ToolRunContext], ToolOutcome]
    is_concurrency_safe: bool = True

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class SessionTrace:
    """Event-sourced JSONL session log ported from `deepseek-harness` Session events."""

    def __init__(self, trace_path: Optional[Path] = None, secrets: Optional[list[str]] = None) -> None:
        self.trace_path = trace_path
        self.secrets = list(secrets or [])
        self.events: list[dict[str, Any]] = []
        self._seq = 0
        if self.trace_path is not None:
            self.trace_path.parent.mkdir(parents=True, exist_ok=True)
            # Fresh trace per run
            self.trace_path.write_text("", encoding="utf-8")

    def append(self, event_type: str, data: dict[str, Any]) -> int:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "type": event_type,
            "data": data,
        }
        self.events.append(rec)
        if self.trace_path is not None:
            line = json.dumps(rec, ensure_ascii=False, default=str)
            if self.secrets:
                line = redact_secrets(line, self.secrets)
            with self.trace_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return self._seq


def validate_message_history(messages: list[dict[str, Any]]) -> None:
    """Enforce tool-call / tool-result pairing invariants (ported from `llm-deepseek/src/serialize.ts`)."""
    pending: set[str] = set()
    for msg in messages:
        role = msg.get("role")
        if role == "assistant":
            if pending:
                raise HarnessLLMError(
                    f"Message history has unresolved tool calls before assistant turn: {sorted(pending)}",
                    code="INVALID_REQUEST",
                )
            calls = msg.get("tool_calls") or []
            ids = [str(c.get("id") or "") for c in calls]
            if len(set(ids)) != len(ids):
                raise HarnessLLMError("Duplicate tool_call id in assistant message", code="INVALID_REQUEST")
            pending = set(ids)
        elif role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            if call_id not in pending:
                raise HarnessLLMError(f"Tool result has no matching call: {call_id}", code="INVALID_REQUEST")
            pending.remove(call_id)
        elif role == "user":
            if pending:
                raise HarnessLLMError(
                    f"Tool calls need immediate results before user turn: {sorted(pending)}",
                    code="INVALID_REQUEST",
                )
    if pending:
        raise HarnessLLMError(f"History ends with unresolved tool calls: {sorted(pending)}", code="INVALID_REQUEST")


def prepare_deepseek_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply DeepSeek thinking replay rules before serialization.

    Per DeepSeek thinking multi-turn spec:
    - Preserve `reasoning_content` on assistant turns within the current user turn's tool chain.
    - Strip `reasoning_content` from older user turns to save bandwidth/tokens.
    """
    last_user_idx = -1
    for i, m in enumerate(messages):
        if m.get("role") == "user":
            last_user_idx = i

    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        copied = dict(m)
        if copied.get("role") == "assistant" and i < last_user_idx:
            copied.pop("reasoning_content", None)
        out.append(copied)
    return out


def chat_completion_step(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: Optional[list[dict[str, Any]]] = None,
    thinking: bool = True,
    max_tokens: int = 8192,
    timeout: float = 180.0,
    temperature: Optional[float] = None,
) -> AssistantTurn:
    """Single-step OpenAI-compatible DeepSeek request with tool_calls & reasoning_content support."""
    if not api_key:
        raise HarnessLLMError("未配置 DEEPSEEK_API_KEY / LLM_API_KEY", code="MISSING_CREDENTIAL")

    validate_message_history(messages)
    wire_messages = prepare_deepseek_messages(messages)

    root = base_url.rstrip("/")
    url = f"{root}/chat/completions" if root.endswith("/v1") else f"{root}/v1/chat/completions"

    body: dict[str, Any] = {
        "model": model,
        "messages": wire_messages,
        "max_tokens": max_tokens,
        "thinking": {"type": "enabled" if thinking else "disabled"},
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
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
    except httpx.TimeoutException as exc:
        raise HarnessLLMError(f"LLM 请求超时：{exc}", code="TIMEOUT") from exc
    except httpx.HTTPError as exc:
        raise HarnessLLMError(f"LLM 传输失败：{type(exc).__name__}: {exc}", code="TRANSPORT") from exc

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code == 429:
        raise HarnessLLMError(f"HTTP 429 限流: {resp.text[:240]}", code="RATE_LIMIT", status_code=429)
    if resp.status_code >= 500:
        raise HarnessLLMError(f"HTTP {resp.status_code} 服务端错误: {resp.text[:240]}", code="SERVER", status_code=resp.status_code)
    if resp.status_code != 200:
        detail = resp.text[:300].replace("\n", " ")
        raise HarnessLLMError(f"HTTP {resp.status_code}: {detail}", code="INVALID_REQUEST", status_code=resp.status_code)

    try:
        data = resp.json()
    except Exception as exc:
        raise HarnessLLMError("LLM 返回内容不是合法 JSON", code="MALFORMED_RESPONSE") from exc

    if data.get("error"):
        raise HarnessLLMError(f"LLM 接口报错：{data['error']}", code="PROVIDER_ERROR")

    choices = data.get("choices") or []
    if not choices:
        raise HarnessLLMError("LLM 响应缺少 choices", code="EMPTY_RESPONSE")

    choice = choices[0]
    msg = choice.get("message") or {}
    raw_content = msg.get("content") or ""
    if isinstance(raw_content, list):
        raw_content = "".join(str(p.get("text") or "") for p in raw_content if isinstance(p, dict))
    content = str(raw_content)
    reasoning = msg.get("reasoning_content")
    reasoning_str = str(reasoning) if isinstance(reasoning, str) and reasoning else None

    tool_calls: list[ToolCall] = []
    for idx, tc in enumerate(msg.get("tool_calls") or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        tc_id = str(tc.get("id") or f"call_{idx}")
        tc_name = str(fn.get("name") or "").strip()
        tc_args = fn.get("arguments")
        if tc_args is None:
            tc_args_str = "{}"
        elif isinstance(tc_args, str):
            tc_args_str = tc_args
        else:
            tc_args_str = json.dumps(tc_args, ensure_ascii=False)
        if tc_name:
            tool_calls.append(ToolCall(id=tc_id, name=tc_name, arguments_raw=tc_args_str))

    finish_reason = str(choice.get("finish_reason") or "stop")
    if not content.strip() and not tool_calls:
        raise HarnessLLMError("LLM 返回空响应（既无正文也无工具调用）", code="EMPTY_RESPONSE")

    usage = data.get("usage") or {}
    cache_hit = int(
        usage.get("prompt_cache_hit_tokens")
        or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        or 0
    )
    provider = base_url.split("//", 1)[-1].split("/", 1)[0]
    return AssistantTurn(
        content=content,
        reasoning_content=reasoning_str,
        tool_calls=tool_calls,
        finish_reason=finish_reason,
        model=model,
        provider=provider,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        duration_ms=elapsed_ms,
        cache_hit_tokens=cache_hit,
    )


@dataclass
class AgentRunResult:
    """Final outcome of one Harness Agent execution."""

    end_reason: str  # "concluded" | "completed" | "max_steps" | "max_tokens"
    steps_taken: int
    final_text: str
    usage_records: list[dict[str, Any]]
    trace_events: int


class DeepSeekHarnessAgent:
    """Bounded tool-calling Agent Loop ported from `deepseek-harness`."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        tools: list[ToolDefinition],
        thinking: bool = True,
        max_steps: int = 6,
        max_tokens: int = 8192,
        max_parallel_tool_calls: int = 4,
        timeout: float = 180.0,
        retry_policy: Optional[RetryPolicy] = None,
        step_caller: Callable[..., AssistantTurn] = chat_completion_step,
        trace: Optional[SessionTrace] = None,
        on_step: Optional[Callable[[int, int, str], None]] = None,
        wrap_up_nudge: Optional[str] = None,
        no_tool_nudge: Optional[Callable[[str, int, int], Optional[str]]] = None,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.system_prompt = system_prompt
        self.tools = list(tools)
        self._tool_map = {t.name: t for t in self.tools}
        self.thinking = thinking
        self.max_steps = max(1, int(max_steps))
        self.max_tokens = max(512, int(max_tokens))
        self.max_parallel_tool_calls = max(1, int(max_parallel_tool_calls))
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()
        self._step_caller = step_caller
        self.trace = trace or SessionTrace()
        self._on_step = on_step
        self._wrap_up_nudge = wrap_up_nudge
        self._no_tool_nudge = no_tool_nudge

    def _call_with_retry(
        self,
        messages: list[dict[str, Any]],
        wire_tools: list[dict[str, Any]],
        *,
        step: int,
    ) -> AssistantTurn:
        last_exc: Optional[HarnessLLMError] = None
        for attempt in range(self.retry_policy.max_retries + 1):
            try:
                return self._step_caller(
                    base_url=self.base_url,
                    api_key=self.api_key,
                    model=self.model,
                    messages=messages,
                    tools=wire_tools,
                    thinking=self.thinking,
                    max_tokens=self.max_tokens,
                    timeout=self.timeout,
                )
            except HarnessLLMError as exc:
                last_exc = exc
                can_retry = (
                    exc.code in self.retry_policy.retryable_codes
                    and attempt < self.retry_policy.max_retries
                )
                self.trace.append(
                    "llm/error",
                    {"step": step, "attempt": attempt + 1, "code": exc.code, "message": str(exc)[:240], "will_retry": can_retry},
                )
                if not can_retry:
                    raise
                time.sleep(self.retry_policy.delay_seconds(attempt))
        assert last_exc is not None
        raise last_exc

    def _execute_one_tool(self, call: ToolCall, step: int) -> tuple[ToolCall, ToolOutcome, ToolRunContext]:
        ctx = ToolRunContext(call_id=call.id, tool_name=call.name, step=step)
        tool_def = self._tool_map.get(call.name)
        if tool_def is None:
            return (
                call,
                ToolOutcome(
                    content=json.dumps(
                        {"ok": False, "error_code": "UNKNOWN_TOOL", "message": f"未知工具：{call.name}"},
                        ensure_ascii=False,
                    ),
                    is_error=True,
                    error_code="UNKNOWN_TOOL",
                ),
                ctx,
            )

        try:
            parsed = json.loads(call.arguments_raw) if call.arguments_raw.strip() else {}
            if not isinstance(parsed, dict):
                raise ValueError("工具参数必须是 JSON 对象")
        except Exception as exc:
            return (
                call,
                ToolOutcome(
                    content=json.dumps(
                        {
                            "ok": False,
                            "error_code": "INVALID_TOOL_ARGUMENTS",
                            "message": (
                                f"工具 {call.name} 参数 JSON 解析失败：{exc}。"
                                "若因单次输出过长导致 JSON 截断，请适当精简内容并修正 JSON 后重试。"
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    is_error=True,
                    error_code="INVALID_TOOL_ARGUMENTS",
                ),
                ctx,
            )

        try:
            outcome = tool_def.handler(parsed, ctx)
            return call, outcome, ctx
        except Exception as exc:
            return (
                call,
                ToolOutcome(
                    content=json.dumps(
                        {
                            "ok": False,
                            "error_code": "TOOL_EXECUTION_ERROR",
                            "message": f"工具 {call.name} 执行异常：{type(exc).__name__}: {exc}",
                        },
                        ensure_ascii=False,
                    ),
                    is_error=True,
                    error_code="TOOL_EXECUTION_ERROR",
                ),
                ctx,
            )

    def _execute_tool_batch(
        self,
        calls: list[ToolCall],
        step: int,
    ) -> tuple[list[dict[str, Any]], bool, list[str], list[tuple[str, Path]]]:
        """Execute a batch of tool calls with parallel groups & exclusive barriers (ported from `batch.ts`)."""
        results_ordered: list[tuple[ToolCall, ToolOutcome, ToolRunContext]] = []
        idx = 0
        while idx < len(calls):
            first = calls[idx]
            first_def = self._tool_map.get(first.name)
            is_par = bool(first_def and first_def.is_concurrency_safe)
            if not is_par:
                results_ordered.append(self._execute_one_tool(first, step))
                idx += 1
                continue

            # Collect contiguous concurrency-safe calls into one parallel group
            group: list[ToolCall] = [first]
            idx += 1
            while idx < len(calls):
                nxt = calls[idx]
                nxt_def = self._tool_map.get(nxt.name)
                if nxt_def and nxt_def.is_concurrency_safe:
                    group.append(nxt)
                    idx += 1
                else:
                    break

            if len(group) == 1:
                results_ordered.append(self._execute_one_tool(group[0], step))
            else:
                workers = min(self.max_parallel_tool_calls, len(group))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = [pool.submit(self._execute_one_tool, c, step) for c in group]
                    for fut in futs:
                        results_ordered.append(fut.result())

        tool_messages: list[dict[str, Any]] = []
        concluded = False
        deferred_texts: list[str] = []
        deferred_images: list[tuple[str, Path]] = []

        for call, outcome, ctx in results_ordered:
            self.trace.append(
                "tool/result",
                {
                    "step": step,
                    "call_id": call.id,
                    "name": call.name,
                    "is_error": outcome.is_error,
                    "error_code": outcome.error_code,
                    "concluded": ctx._concluded,
                    "result_chars": len(outcome.content),
                    "meta": outcome.meta,
                },
            )
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": outcome.content,
                }
            )
            if ctx._concluded:
                concluded = True
            deferred_texts.extend(ctx._deferred_texts)
            deferred_images.extend(ctx._deferred_images)

        return tool_messages, concluded, deferred_texts, deferred_images

    def run(
        self,
        user_text: str,
        *,
        image_paths: Optional[list[Path]] = None,
    ) -> AgentRunResult:
        """Execute one complete multi-step agent turn until `conclude_turn()`, text stop, or `max_steps`."""
        messages: list[dict[str, Any]] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})

        valid_images = [Path(p) for p in (image_paths or []) if Path(p).is_file()]
        if valid_images:
            initial_content: Any = [{"type": "text", "text": user_text}]
            for img in valid_images:
                initial_content.append(
                    {"type": "image_url", "image_url": {"url": encode_image_data_uri(img)}}
                )
        else:
            initial_content = user_text
        messages.append({"role": "user", "content": initial_content})

        wire_tools = [t.to_openai_tool() for t in self.tools]
        usage_records: list[dict[str, Any]] = []
        final_text = ""
        end_reason = "max_steps"
        steps_taken = 0
        vision_degraded = False

        self.trace.append(
            "turn/start",
            {
                "model": self.model,
                "max_steps": self.max_steps,
                "thinking": self.thinking,
                "tools": [t.name for t in self.tools],
                "initial_images": len(valid_images),
            },
        )

        for step in range(1, self.max_steps + 1):
            steps_taken = step
            self.trace.append("step/start", {"step": step, "max_steps": self.max_steps})
            if self._on_step is not None:
                self._on_step(step, self.max_steps, f"Agent 第 {step}/{self.max_steps} 步思考与工具调度")

            try:
                turn = self._call_with_retry(messages, wire_tools, step=step)
            except HarnessLLMError as exc:
                # Auto-downgrade vision payload on step 1 if model rejects image_url
                if step == 1 and valid_images and not vision_degraded and exc.code == "INVALID_REQUEST":
                    vision_degraded = True
                    messages[-1] = {"role": "user", "content": user_text}
                    self.trace.append("llm/vision_fallback", {"step": step, "reason": str(exc)[:200]})
                    turn = self._call_with_retry(messages, wire_tools, step=step)
                else:
                    self.trace.append("turn/end", {"reason": "error", "steps_taken": steps_taken, "error": str(exc)[:240]})
                    raise

            usage_records.append(
                {
                    "stage": f"agent_step_{step}",
                    "provider": turn.provider,
                    "model": turn.model,
                    "prompt_tokens": turn.prompt_tokens,
                    "cache_hit_tokens": turn.cache_hit_tokens,
                    "completion_tokens": turn.completion_tokens,
                    "duration_ms": turn.duration_ms,
                }
            )
            self.trace.append(
                "assistant/message",
                {
                    "step": step,
                    "finish_reason": turn.finish_reason,
                    "content_chars": len(turn.content),
                    "reasoning_chars": len(turn.reasoning_content or ""),
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "args_chars": len(tc.arguments_raw)}
                        for tc in turn.tool_calls
                    ],
                    "prompt_tokens": turn.prompt_tokens,
                    "cache_hit_tokens": turn.cache_hit_tokens,
                    "completion_tokens": turn.completion_tokens,
                    "duration_ms": turn.duration_ms,
                },
            )

            # Append durable assistant turn (preserving DeepSeek `reasoning_content` for tool-call chains)
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": turn.content or "",
            }
            if turn.reasoning_content:
                assistant_msg["reasoning_content"] = turn.reasoning_content
            if turn.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments_raw},
                    }
                    for tc in turn.tool_calls
                ]
            messages.append(assistant_msg)
            if turn.content.strip():
                final_text = turn.content.strip()

            # Case 1: Model requested tool calls
            if turn.tool_calls:
                for tc in turn.tool_calls:
                    self.trace.append(
                        "tool/call",
                        {"step": step, "call_id": tc.id, "name": tc.name, "args_preview": tc.arguments_raw[:180]},
                    )
                tool_msgs, concluded, deferred_texts, deferred_images = self._execute_tool_batch(turn.tool_calls, step)
                messages.extend(tool_msgs)
                self.trace.append("step/end", {"step": step, "concluded": concluded})

                if concluded:
                    end_reason = "concluded"
                    break

                # Inject deferred contexts (e.g. keyframes inspected by tool) + final-step wrap-up nudge
                next_step_parts: list[dict[str, Any]] = []
                for txt in deferred_texts:
                    next_step_parts.append({"type": "text", "text": txt})
                for label, img_path in deferred_images:
                    next_step_parts.append({"type": "text", "text": label})
                    next_step_parts.append(
                        {"type": "image_url", "image_url": {"url": encode_image_data_uri(img_path)}}
                    )
                if step == self.max_steps - 1 and self._wrap_up_nudge:
                    next_step_parts.append({"type": "text", "text": self._wrap_up_nudge})

                if next_step_parts:
                    if len(next_step_parts) == 1 and next_step_parts[0]["type"] == "text":
                        messages.append({"role": "user", "content": next_step_parts[0]["text"]})
                    else:
                        messages.append({"role": "user", "content": next_step_parts})
                continue

            # Case 2: No tool calls emitted
            self.trace.append("step/end", {"step": step, "concluded": False})
            if turn.finish_reason == "length":
                end_reason = "max_tokens"
                break

            if self._no_tool_nudge is not None and step < self.max_steps:
                nudge = self._no_tool_nudge(final_text, step, self.max_steps)
                if nudge:
                    messages.append({"role": "user", "content": nudge})
                    continue

            end_reason = "completed"
            break

        self.trace.append(
            "turn/end",
            {"reason": end_reason, "steps_taken": steps_taken, "total_events": len(self.trace.events)},
        )
        return AgentRunResult(
            end_reason=end_reason,
            steps_taken=steps_taken,
            final_text=final_text,
            usage_records=usage_records,
            trace_events=len(self.trace.events),
        )
