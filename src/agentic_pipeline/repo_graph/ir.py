"""Dependency-free graph intermediate representation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class GraphNode:
    id: str
    name: str
    service: str
    lang: str
    type: str
    file: str | None = None
    props: dict[str, Any] = field(default_factory=dict)
    span: list[int] | None = None


@dataclass(frozen=True)
class GraphEdge:
    src: str
    dst: str
    type: str
    resolved: str
    confidence: float
    pass_name: str
    span: list[int] | None = None
    props: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FileFacts:
    lang: str
    file_id: str
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    props: dict[str, Any] = field(default_factory=dict)
    digest: str = ""
    # The names a parsed file's imports bind (module, imported name, local
    # alias, line). None means "not read": a file stored before bindings existed,
    # or one the parser did not read. The TESTED_BY pass needs them, so a stored
    # parsed file with None is parsed again.
    bindings: tuple[dict[str, Any], ...] | None = None
    # What the extractor knew when it read the file (see `extract.FACTS_VERSION`).
    # Facts stored by an older extractor have a lower number and the file is read
    # again, so a feature or a step definition an older build could not see is
    # not hidden by the cache.
    version: int = 0


@dataclass(frozen=True)
class NodeRecord:
    id: str
    name: str
    type: str
    service: str
    lang: str
    file: str | None
    span_start: int | None
    span_end: int | None
    props: dict[str, Any]

    def as_query_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["span"] = _span(self.span_start, self.span_end)
        return result


@dataclass(frozen=True)
class EdgeRecord:
    src: str
    dst: str
    type: str
    resolved: str
    confidence: float
    pass_name: str
    span_start: int | None
    span_end: int | None
    props: dict[str, Any]

    def as_query_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["span"] = _span(self.span_start, self.span_end)
        return result


def _span(start: int | None, end: int | None) -> list[int] | None:
    return [start, end] if start is not None and end is not None else None
