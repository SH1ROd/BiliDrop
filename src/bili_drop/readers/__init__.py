"""Platform reader registry: routes incoming share text/URLs to the matching BaseReader."""

from __future__ import annotations

from typing import Optional

from .base import BaseReader, ReaderError, ResolvedTarget


class ReaderRegistry:
    def __init__(self) -> None:
        self._readers: list[BaseReader] = []

    def register(self, reader: BaseReader) -> None:
        self._readers.append(reader)

    def list_platforms(self) -> list[str]:
        return [r.platform for r in self._readers]

    def match(self, raw_input: str) -> Optional[BaseReader]:
        for reader in self._readers:
            if reader.can_handle(raw_input):
                return reader
        return None

    def get(self, platform: str) -> Optional[BaseReader]:
        for reader in self._readers:
            if reader.platform == platform:
                return reader
        return None

    def resolve(self, raw_input: str) -> tuple[BaseReader, ResolvedTarget]:
        reader = self.match(raw_input)
        if reader is None:
            supported = " / ".join(self.list_platforms()) or "none"
            raise ReaderError(f"暂不支持该链接或文本内容（当前已启用平台：{supported}）")
        target = reader.resolve(raw_input)
        return reader, target


__all__ = ["BaseReader", "ReaderError", "ReaderRegistry", "ResolvedTarget"]
