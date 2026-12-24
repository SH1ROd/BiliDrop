"""Core data contracts shared across readers, AI pipeline, mailer and web layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ContentBundle:
    """Platform-agnostic extracted content contract produced by every BaseReader."""

    platform: str  # "bilibili" (future: "xiaohongshu")
    canonical_id: str  # e.g. "BV1xxxx"
    part: int = 1
    part_title: str = ""
    canonical_url: str = ""
    title: str = ""
    author: str = ""
    published_at: str = ""
    duration_sec: int = 0
    cover_url: str = ""
    category: str = ""
    tags: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    description: str = ""
    external_links: list[dict[str, str]] = field(default_factory=list)
    chapters: list[dict[str, Any]] = field(default_factory=list)
    transcript_source: str = "none"  # "subtitle:zh" / "subtitle:ai-zh" / "asr:deepseek" / "none"
    transcript_segments: list[dict[str, Any]] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    danmaku: list[dict[str, Any]] = field(default_factory=list)
    danmaku_peaks: list[dict[str, Any]] = field(default_factory=list)
    keyframes: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def cache_key(self) -> str:
        return f"{self.platform}:{self.canonical_id}:p{self.part}"

    def timestamp_url(self, seconds: int) -> str:
        """Build a clickable deep link into the video at `seconds` (always carries `t=` for consistent pill styling)."""
        sec = max(0, int(seconds))
        if self.platform == "bilibili" and self.canonical_id:
            base = f"https://www.bilibili.com/video/{self.canonical_id}"
            params = []
            if self.part > 1:
                params.append(f"p={self.part}")
            params.append(f"t={sec}")
            return f"{base}?{'&'.join(params)}"
        return self.canonical_url

    def full_transcript_text(self) -> str:
        lines: list[str] = []
        for seg in self.transcript_segments:
            ts = seg.get("timestamp") or "00:00"
            txt = (seg.get("text") or "").strip()
            if txt:
                lines.append(f"[{ts}] {txt}")
        return "\n".join(lines)


@dataclass
class TakeawayItem:
    title: str
    detail: str
    timestamp: str = ""


@dataclass
class BriefSummary:
    """Pass 2 output: compact 3-minute executive overview placed at the top of the email."""

    one_liner: str
    worth_watching: str = ""
    audience: str = ""
    pitfall_alert: str = ""
    quick_takeaways: list[TakeawayItem] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    overview_branches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "one_liner": self.one_liner,
            "verdict": {
                "worth_watching": self.worth_watching,
                "audience": self.audience,
                "pitfall_alert": self.pitfall_alert or None,
            },
            "quick_takeaways": [
                {"title": t.title, "detail": t.detail, "timestamp": t.timestamp}
                for t in self.quick_takeaways
            ],
            "keywords": self.keywords,
            "overview_branches": self.overview_branches,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BriefSummary":
        verdict = data.get("verdict") if isinstance(data.get("verdict"), dict) else {}
        takeaways: list[TakeawayItem] = []
        for item in data.get("quick_takeaways") or []:
            if isinstance(item, dict) and (item.get("title") or item.get("detail")):
                takeaways.append(
                    TakeawayItem(
                        title=str(item.get("title") or "").strip(),
                        detail=str(item.get("detail") or "").strip(),
                        timestamp=str(item.get("timestamp") or "").strip(),
                    )
                )
        keywords = [str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()]
        branches: list[dict[str, Any]] = []
        for br in data.get("overview_branches") or []:
            if isinstance(br, dict) and br.get("label"):
                items = [str(x).strip() for x in (br.get("items") or []) if str(x).strip()]
                if items:
                    branches.append({"label": str(br["label"]).strip(), "items": items[:3]})
        return cls(
            one_liner=str(data.get("one_liner") or "").strip(),
            worth_watching=str(verdict.get("worth_watching") or "").strip(),
            audience=str(verdict.get("audience") or "").strip(),
            pitfall_alert=str(verdict.get("pitfall_alert") or "").strip(),
            quick_takeaways=takeaways[:6],
            keywords=keywords[:6],
            overview_branches=branches[:4],
        )


@dataclass
class SummaryResult:
    """Combined 2-pass LLM report output."""

    brief: BriefSummary
    deep_markdown: str
    model_deep: str
    model_brief: str
    usage_records: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class MemberRecord:
    id: int
    name: str
    email: str
    token_hash: str
    token_hint: str
    token_encrypted: str = ""
    enabled: bool = True
    credits_remaining: int = -1       # -1 = unlimited (family/admin), >=0 = credit pack
    daily_limit: int = 0              # 0 = unlimited, >0 = max non-failed tasks per CST day
    allow_force_refresh: bool = True  # False = hosted users must use 7-day shared cache
    note: str = ""                    # Channel / order note (e.g. xianyu order id)
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class TaskRecord:
    id: str
    member_id: int
    raw_input: str
    platform: str = ""
    canonical_id: str = ""
    part: int = 1
    canonical_url: str = ""
    title: str = ""
    status: str = "queued"
    force_refresh: bool = False
    cache_hit: bool = False
    cache_id: Optional[int] = None
    credit_charged: bool = False
    retry_count: int = 0
    error_message: str = ""
    progress: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = 0.0
    started_at: float = 0.0
    finished_at: float = 0.0
    member_name: str = ""
    member_email: str = ""


@dataclass
class CacheRecord:
    id: int
    cache_key: str
    platform: str
    canonical_id: str
    part: int
    title: str
    author: str
    canonical_url: str
    brief: BriefSummary
    deep_markdown: str
    html_path: str
    archive_zip_path: str
    keyframes: list[dict[str, Any]]
    meta: dict[str, Any]
    created_at: float
    expires_at: float
