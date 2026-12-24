"""Two-pass LLM report orchestration: Pass 1 Deep Research -> Pass 2 3-Min Brief + timestamp linkification."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

from ..ai.client import LLMError, LLMResponse, chat_completion
from ..ai.prompts import (
    BRIEF_SUMMARY_SYSTEM_PROMPT,
    DEEP_REPORT_SYSTEM_PROMPT,
    MISMATCH_MARKER,
    build_brief_user_prompt,
    build_deep_user_prompt,
)
from ..config import Settings
from ..models import BriefSummary, ContentBundle, SummaryResult, TakeawayItem

_TS_TOKEN_RE = re.compile(r"(?<!\[)\[(\d{1,2}:\d{2}(?::\d{2})?)\](?!\()")
# Collapse back-to-back timestamp spam like `[08:11] [08:14] [08:23]` or `[08:11]、[08:14]` into a single anchor
_TS_CLUSTER_RE = re.compile(
    r"(?<!\[)\[(\d{1,2}:\d{2}(?::\d{2})?)\](?!\()(?:[\s、,，/—–-]*\[(\d{1,2}:\d{2}(?::\d{2})?)\](?!\())+"
)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class SummarizationError(RuntimeError):
    """Raised when Pass 1 or Pass 2 summarization fails or content mismatches."""


def parse_timestamp_to_seconds(ts: str) -> int:
    """Convert `mm:ss` or `h:mm:ss` to integer seconds."""
    parts = (ts or "").strip().strip("[]").split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return max(0, nums[0] * 60 + nums[1])
    if len(nums) == 3:
        return max(0, nums[0] * 3600 + nums[1] * 60 + nums[2])
    return 0


def deduplicate_timestamp_clusters(markdown_text: str) -> str:
    """Collapse consecutive timestamp clusters (e.g. `[08:11] [08:14] [08:23]`) into the first timestamp only."""
    return _TS_CLUSTER_RE.sub(lambda m: f"[{m.group(1)}]", markdown_text or "")


def linkify_timestamps(markdown_text: str, bundle: ContentBundle) -> str:
    """De-clutter consecutive timestamps and turn `[mm:ss]` tokens into clickable Bilibili deep-link markdown."""
    cleaned = deduplicate_timestamp_clusters(markdown_text or "")

    def _repl(match: re.Match[str]) -> str:
        ts = match.group(1)
        sec = parse_timestamp_to_seconds(ts)
        url = bundle.timestamp_url(sec)
        return f"[{ts}]({url})"

    return _TS_TOKEN_RE.sub(_repl, cleaned)


def _extract_json_string_field(raw: str, key: str) -> str:
    """Best-effort regex extractor for a single JSON string field when full JSON parsing fails."""
    m = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw or "", re.DOTALL)
    if not m:
        return ""
    try:
        return str(json.loads(f'"{m.group(1)}"')).strip()
    except Exception:
        return m.group(1).strip()


def parse_brief_json(raw_text: str, fallback_title: str = "") -> BriefSummary:
    """Robustly parse Pass 2 JSON output (never leaks raw `{ "one_liner": ...` into emails)."""
    s = (raw_text or "").strip()
    m = _JSON_FENCE_RE.search(s)
    candidate = m.group(1) if m else s
    # Extract outermost JSON object if extra prose leaked around it
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            candidate = candidate[start : end + 1]
    try:
        data = json.loads(candidate)
        if isinstance(data, dict) and data.get("one_liner"):
            return BriefSummary.from_dict(data)
    except Exception:
        pass

    # Recovery path: pull clean field strings via regex instead of dumping raw JSON syntax
    extracted_one_liner = _extract_json_string_field(candidate, "one_liner")
    extracted_worth = _extract_json_string_field(candidate, "worth_watching")
    extracted_audience = _extract_json_string_field(candidate, "audience")
    if extracted_one_liner:
        return BriefSummary(
            one_liner=extracted_one_liner[:120],
            worth_watching=extracted_worth or "请直接阅读下方深度研报",
            audience=extracted_audience,
            quick_takeaways=[TakeawayItem(title="核心速览", detail=extracted_one_liner[:120])],
        )

    # Pure prose fallback (strip any leading JSON punctuation)
    clean_lines = [
        ln.strip()
        for ln in s.splitlines()
        if ln.strip() and not ln.strip().startswith(("{", "}", "[", "]", '"', "```"))
    ]
    clean_first = " ".join(clean_lines[:2]).strip()[:120]
    safe_one_liner = clean_first or (
        f"《{fallback_title}》深度研报已整理完毕" if fallback_title else "深度研报已整理完毕"
    )
    return BriefSummary(
        one_liner=safe_one_liner,
        worth_watching="请直接阅读下方深度研报",
        quick_takeaways=[TakeawayItem(title="核心速览", detail=safe_one_liner)],
    )


def summarize_bundle_legacy(
    bundle: ContentBundle,
    settings: Settings,
    *,
    llm_caller: Callable[..., LLMResponse] = chat_completion,
    on_stage: Optional[Callable[[str, str], None]] = None,
) -> SummaryResult:
    """Execute the legacy 2-pass LLM report pipeline (Pass 1 Deep Research -> Pass 2 3-Min Brief)."""
    def _stage(stage: str, msg: str) -> None:
        if on_stage is not None:
            on_stage(stage, msg)

    usage_records: list[dict[str, Any]] = []

    # ---- Pass 1: Deep Research (thinking + vision keyframes) ----------------
    _stage("summarizing_deep", f"Pass 1：调用 {settings.llm_deep_model} 生成深度笔记研报")
    deep_user_text = build_deep_user_prompt(bundle, max_source_chars=settings.max_source_chars)

    deep_api_key = (settings.vlm_api_key or settings.llm_api_key).strip()
    deep_base_url = (settings.vlm_base_url or settings.llm_base_url).strip()
    deep_model = (settings.vlm_model or settings.llm_deep_model).strip()
    frame_paths = [Path(kf["path"]) for kf in bundle.keyframes if kf.get("path") and Path(kf["path"]).is_file()]

    try:
        res_deep = llm_caller(
            base_url=deep_base_url,
            api_key=deep_api_key,
            model=deep_model,
            system_prompt=DEEP_REPORT_SYSTEM_PROMPT,
            user_text=deep_user_text,
            image_paths=frame_paths if frame_paths else None,
            thinking=settings.llm_deep_thinking,
            timeout=settings.llm_timeout_seconds,
        )
    except LLMError as exc:
        # If vision payload was rejected by a non-vision model, retry text-only automatically
        if frame_paths:
            bundle.warnings.append(f"多模态看图请求失败（{exc}），已自动降级为纯文本深度研报 + 内嵌关键帧")
            try:
                res_deep = llm_caller(
                    base_url=settings.llm_base_url,
                    api_key=settings.llm_api_key,
                    model=settings.llm_deep_model,
                    system_prompt=DEEP_REPORT_SYSTEM_PROMPT,
                    user_text=deep_user_text,
                    image_paths=None,
                    thinking=settings.llm_deep_thinking,
                    timeout=settings.llm_timeout_seconds,
                )
            except LLMError as exc2:
                raise SummarizationError(f"Pass 1 深度研报生成失败：{exc2}") from exc2
        else:
            raise SummarizationError(f"Pass 1 深度研报生成失败：{exc}") from exc

    usage_records.append(
        {
            "stage": "pass1_deep",
            "provider": res_deep.provider,
            "model": res_deep.model,
            "prompt_tokens": res_deep.prompt_tokens,
            "cache_hit_tokens": res_deep.cache_hit_tokens,
            "completion_tokens": res_deep.completion_tokens,
            "duration_ms": res_deep.duration_ms,
        }
    )

    deep_md = res_deep.text.strip()
    if MISMATCH_MARKER in deep_md[:60]:
        reason = deep_md.partition(MISMATCH_MARKER)[2].strip()[:180]
        raise SummarizationError(f"{MISMATCH_MARKER} 抓取内容与视频标题不一致，已中止生成：{reason or '请检查链接或重试'}")

    # ---- Pass 2: 3-Minute Executive Brief (fast, low friction) --------------
    _stage("summarizing_brief", f"Pass 2：调用 {settings.llm_brief_model} 提炼 3 分钟速览")
    brief_user_text = build_brief_user_prompt(bundle, deep_md)
    try:
        res_brief = llm_caller(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_brief_model,
            system_prompt=BRIEF_SUMMARY_SYSTEM_PROMPT,
            user_text=brief_user_text,
            image_paths=None,
            thinking=settings.llm_brief_thinking,
            json_mode=True,
            timeout=90.0,
        )
        usage_records.append(
            {
                "stage": "pass2_brief",
                "provider": res_brief.provider,
                "model": res_brief.model,
                "prompt_tokens": res_brief.prompt_tokens,
                "cache_hit_tokens": res_brief.cache_hit_tokens,
                "completion_tokens": res_brief.completion_tokens,
                "duration_ms": res_brief.duration_ms,
            }
        )
        brief = parse_brief_json(res_brief.text, fallback_title=bundle.title)
    except LLMError as exc:
        bundle.warnings.append(f"Pass 2 速览提炼降级：{exc}")
        brief = BriefSummary(
            one_liner=f"《{bundle.title}》深度笔记研报已生成，请直接阅览正文。",
            worth_watching="请查看下方深度研报",
        )

    return SummaryResult(
        brief=brief,
        deep_markdown=deep_md,
        model_deep=res_deep.model,
        model_brief=settings.llm_brief_model,
        usage_records=usage_records,
    )


def summarize_bundle(
    bundle: ContentBundle,
    settings: Settings,
    *,
    llm_caller: Callable[..., LLMResponse] = chat_completion,
    on_stage: Optional[Callable[[str, str], None]] = None,
    work_dir: Optional[Path] = None,
) -> SummaryResult:
    """Unified report summarization entrypoint.

    - Uses built-in DeepSeek Agent Harness (`report_mode="harness"`, default) when no custom
      legacy `llm_caller` override is supplied.
    - Falls back cleanly to hardened 2-pass `summarize_bundle_legacy` if `report_mode="legacy"`
      or if the Agent Harness hits a non-mismatch runtime failure.
    """
    use_harness = (
        (settings.report_mode or "harness").strip().lower() == "harness"
        and llm_caller is chat_completion
    )
    if not use_harness:
        return summarize_bundle_legacy(
            bundle,
            settings,
            llm_caller=llm_caller,
            on_stage=on_stage,
        )

    from .report_agent import run_report_agent

    try:
        return run_report_agent(
            bundle,
            settings,
            work_dir=work_dir,
            on_stage=on_stage,
        )
    except SummarizationError as exc:
        if MISMATCH_MARKER in str(exc) or "内容不符" in str(exc):
            raise
        bundle.warnings.append(f"Agent Harness 降级为经典两段式生成：{exc}")
        return summarize_bundle_legacy(
            bundle,
            settings,
            llm_caller=llm_caller,
            on_stage=on_stage,
        )
