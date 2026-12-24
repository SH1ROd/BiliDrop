"""Abstract reader interface for multi-platform extensibility (Bilibili V1, Xiaohongshu V2+)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..models import ContentBundle


class ReaderError(RuntimeError):
    """Readable error raised when parsing or extracting platform content fails."""


@dataclass(frozen=True)
class ResolvedTarget:
    platform: str
    canonical_id: str
    part: int = 1
    canonical_url: str = ""
    raw_url: str = ""

    @property
    def cache_key(self) -> str:
        return f"{self.platform}:{self.canonical_id}:p{self.part}"


ProgressCallback = Callable[[str, str], None]


class BaseReader(ABC):
    """Every supported platform implements this interface and produces a `ContentBundle`."""

    platform: str = ""

    @abstractmethod
    def can_handle(self, raw_input: str) -> bool:
        """Quick check whether `raw_input` (URL or mobile share text) belongs to this platform."""

    @abstractmethod
    def resolve(self, raw_input: str) -> ResolvedTarget:
        """Clean share text, resolve short links safely (SSRF-checked), and normalize canonical ID."""

    @abstractmethod
    def extract(
        self,
        target: ResolvedTarget,
        work_dir: Path,
        *,
        on_progress: Optional[ProgressCallback] = None,
    ) -> ContentBundle:
        """Perform full-dimension extraction and return a unified `ContentBundle`."""
