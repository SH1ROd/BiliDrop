"""DeepSeek official Search API client (`POST /v1/tools/search`) ported from `deepseek-harness`.

Reference upstream source:
- `archive/deepseek-harness/packages/web/web-deepseek-api/src/search.ts`
- `archive/deepseek-harness/packages/web/web-deepseek-api/src/transport.ts`

Uses the same `DEEPSEEK_API_KEY` and enforces a strict per-run call budget so
the report agent can fact-check terms, tools, or regulations without unbounded cost.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import httpx

MAX_ORI_QUESTION_LENGTH = 128
MAX_SEARCH_COUNT = 8
DEFAULT_SEARCH_COUNT = 5
MAX_SNIPPET_CHARS = 320


class WebSearchError(RuntimeError):
    """Structured error matching `deepseek-harness` `WebError` categories."""

    def __init__(self, message: str, code: str = "WEB_PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SearchResultItem:
    title: str
    url: str
    site_name: str = ""
    date: str = ""
    snippet: str = ""
    summary: str = ""

    def to_dict(self) -> dict[str, str]:
        out: dict[str, str] = {
            "title": self.title,
            "url": self.url,
        }
        if self.site_name:
            out["site_name"] = self.site_name
        if self.date:
            out["date"] = self.date
        if self.summary:
            out["summary"] = self.summary
        elif self.snippet:
            out["snippet"] = self.snippet
        return out


@dataclass(frozen=True)
class SearchResponse:
    query: str
    results: list[SearchResultItem]
    duration_ms: int


def _search_endpoint(base_url: str) -> str:
    root = (base_url or "https://api.deepseek.com").strip().rstrip("/")
    if root.endswith("/v1"):
        return f"{root}/tools/search"
    return f"{root}/v1/tools/search"


def _clip(text: Any, limit: int) -> str:
    s = str(text or "").strip().replace("\r\n", "\n")
    if len(s) <= limit:
        return s
    return s[: limit - 1].rstrip() + "…"


def deepseek_web_search(
    *,
    base_url: str,
    api_key: str,
    query: str,
    count: int = DEFAULT_SEARCH_COUNT,
    ori_question: str = "",
    need_content: bool = False,
    timeout: float = 20.0,
) -> SearchResponse:
    """Invoke DeepSeek's direct `/v1/tools/search` endpoint (no redirects, per upstream transport.ts)."""
    clean_query = (query or "").strip()
    if not clean_query:
        raise WebSearchError("搜索词不能为空", code="INVALID_QUERY")
    if not api_key:
        raise WebSearchError("未配置 DEEPSEEK_API_KEY，无法执行联网搜索", code="WEB_PROVIDER_CREDENTIAL_MISSING")

    clamped_count = max(1, min(int(count or DEFAULT_SEARCH_COUNT), MAX_SEARCH_COUNT))
    endpoint = _search_endpoint(base_url)
    payload: dict[str, Any] = {
        "query": clean_query,
        "count": clamped_count,
        "need_content": bool(need_content),
    }
    clean_ori = (ori_question or "").strip()
    if clean_ori:
        payload["ori_question"] = clean_ori[:MAX_ORI_QUESTION_LENGTH]

    t0 = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
    except httpx.TimeoutException as exc:
        raise WebSearchError(f"DeepSeek 联网搜索超时：{exc}", code="TIMEOUT") from exc
    except httpx.HTTPError as exc:
        raise WebSearchError(f"DeepSeek 联网搜索网络异常：{type(exc).__name__}: {exc}", code="TRANSPORT") from exc

    elapsed_ms = int((time.monotonic() - t0) * 1000)

    if resp.status_code == 429:
        raise WebSearchError("DeepSeek 联网搜索触发速率限制（HTTP 429），请稍后或跳过搜索", code="RATE_LIMIT")
    if resp.status_code in (401, 403):
        raise WebSearchError(f"DeepSeek 联网搜索鉴权失败（HTTP {resp.status_code}）", code="WEB_PROVIDER_ERROR")
    if resp.status_code != 200:
        detail = resp.text[:200].replace("\n", " ")
        raise WebSearchError(f"DeepSeek 联网搜索返回 HTTP {resp.status_code}: {detail}", code="WEB_PROVIDER_ERROR")

    try:
        data = resp.json()
    except Exception as exc:
        raise WebSearchError("DeepSeek 联网搜索返回非 JSON 响应", code="MALFORMED_RESPONSE") from exc

    raw_results = data.get("results")
    if not isinstance(raw_results, list):
        raise WebSearchError("DeepSeek 联网搜索响应缺少 results 数组", code="MALFORMED_RESPONSE")

    items: list[SearchResultItem] = []
    for entry in raw_results[:clamped_count]:
        if not isinstance(entry, dict):
            continue
        title = _clip(entry.get("title"), 120)
        url = str(entry.get("url") or "").strip()
        if not title and not url:
            continue
        items.append(
            SearchResultItem(
                title=title or url,
                url=url,
                site_name=_clip(entry.get("site_name"), 40),
                date=_clip(entry.get("date"), 32),
                snippet=_clip(entry.get("snippet"), MAX_SNIPPET_CHARS),
                summary=_clip(entry.get("summary"), MAX_SNIPPET_CHARS),
            )
        )

    return SearchResponse(query=clean_query, results=items, duration_ms=elapsed_ms)


@dataclass
class BudgetedWebSearcher:
    """Thread-safe hard-capped wrapper enforcing per-report web search limits."""

    base_url: str
    api_key: str
    enabled: bool = True
    max_calls: int = 2
    ori_question: str = ""
    timeout: float = 20.0
    search_fn: Callable[..., SearchResponse] = deepseek_web_search
    calls_used: int = 0
    queries: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def remaining(self) -> int:
        if not self.enabled:
            return 0
        return max(0, self.max_calls - self.calls_used)

    def search(self, query: str, count: int = DEFAULT_SEARCH_COUNT) -> tuple[Optional[SearchResponse], Optional[str]]:
        """Execute a budgeted search. Returns `(response, error_message)` without raising on budget exhaustion."""
        clean_q = (query or "").strip()
        if not clean_q:
            return None, "INVALID_QUERY: 请提供明确的中文或英文搜索关键词。"

        with self._lock:
            if not self.enabled or self.max_calls <= 0:
                return None, "WEB_SEARCH_DISABLED: 当前配置已关闭联网搜索，请仅基于视频素材完成研报。"
            if self.calls_used >= self.max_calls:
                return (
                    None,
                    f"WEB_SEARCH_BUDGET_EXCEEDED: 本次研报联网搜索额度已用尽（上限 {self.max_calls} 次）。"
                    "请不再发起搜索，直接结合已有素材与前次检索结果整理并提交研报。",
                )
            # Reserve slot upfront so concurrent parallel tool calls can never bypass max_calls
            self.calls_used += 1
            self.queries.append(clean_q)

        try:
            res = self.search_fn(
                base_url=self.base_url,
                api_key=self.api_key,
                query=clean_q,
                count=count,
                ori_question=self.ori_question,
                timeout=self.timeout,
            )
            return res, None
        except WebSearchError as exc:
            return None, f"{exc.code}: {exc}"
        except Exception as exc:
            return None, f"WEB_PROVIDER_ERROR: 联网搜索异常（{type(exc).__name__}: {exc}）"
