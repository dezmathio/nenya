from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    detector: str
    severity: str  # low | medium | high
    title: str
    span_ids: list[str]
    suggested_fix: str
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_event(self, seq: int) -> dict[str, Any]:
        return {
            "kind": "finding",
            "seq": seq,
            "detector": self.detector,
            "severity": self.severity,
            "title": self.title,
            "span_ids": self.span_ids,
            "suggested_fix": self.suggested_fix,
            "attrs": self.attrs,
        }
