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
