"""Structured diagnostics compatible with the ``sigil.diag/1`` schema.

Every diagnostic carries content-anchored spans (file hash + snippet hash),
a deterministic id, an optional machine-applicable fix and provenance.
All Span offsets are UTF-8 byte offsets (per the language spec); SourceFile
keeps a char-index <-> byte-offset table so mapping and slicing stay correct.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Any

from . import TOOL
from .hashing import digest_text


class SourceFile:
    def __init__(self, path: str, text: str) -> None:
        self.path = path.replace("\\", "/")
        self.text = text
        self.file_hash = digest_text(text)
        self._byte_offsets = [0] * (len(text) + 1)
        b = 0
        for i, ch in enumerate(text):
            self._byte_offsets[i] = b
            b += len(ch.encode("utf-8"))
        self._byte_offsets[len(text)] = b
        self.byte_len = b

    def char_index(self, byte_offset: int) -> int:
        off = max(0, min(byte_offset, self.byte_len))
        return max(0, bisect.bisect_right(self._byte_offsets, off) - 1)

    def line_col(self, offset: int) -> tuple[int, int]:
        idx = self.char_index(offset)
        line = self.text.count("\n", 0, idx) + 1
        last_nl = self.text.rfind("\n", 0, idx)
        col = idx - last_nl
        return line, col

    def slice_bytes(self, start: int, end: int) -> str:
        i = self.char_index(start)
        j = self.char_index(end)
        if j < i:
            j = i
        return self.text[i:j]

    def snippet(self, start: int, end: int, limit: int = 80) -> str:
        s = self.slice_bytes(start, end)
        if len(s) > limit:
            s = s[: limit - 1] + "…"
        return s


@dataclass(frozen=True)
class Span:
    file: SourceFile
    start: int
    end: int

    def snippet(self) -> str:
        return self.file.snippet(self.start, self.end)

    def snippet_hash(self) -> str:
        return digest_text(self.file.slice_bytes(self.start, self.end))

    def with_end(self, end: int) -> "Span":
        return Span(self.file, self.start, end)


def join_span(a: Span, b: Span) -> Span:
    assert a.file is b.file
    return Span(a.file, a.start, b.end)


@dataclass
class TextEdit:
    file: SourceFile
    start: int
    end: int
    new_text: str

    def to_json(self) -> dict[str, Any]:
        start = max(0, min(self.start, self.file.byte_len))
        end = max(start, min(self.end, self.file.byte_len))
        return {
            "file": self.file.path,
            "range": {"start": start, "end": end},
            "expect_snippet_hash": digest_text(self.file.slice_bytes(start, end)),
            "new_text": self.new_text,
        }


@dataclass
class Fix:
    title: str
    kind: str  # text | spatch | manifest
    confidence: str  # high | medium | low
    safety: str  # exact | type-directed | intent-dependent | unsafe
    requires: list[dict[str, Any]] = field(default_factory=list)
    edits: list[TextEdit] = field(default_factory=list)
    rationale: str | None = None
    fix_id: str = "fix-1"

    def to_json(self) -> dict[str, Any]:
        obj: dict[str, Any] = {
            "id": self.fix_id,
            "title": self.title,
            "kind": self.kind,
            "confidence": self.confidence,
            "safety": self.safety,
            "requires": self.requires,
        }
        if self.edits:
            obj["edits"] = [e.to_json() for e in self.edits]
        if self.rationale:
            obj["rationale"] = self.rationale
        return obj


@dataclass
class Diagnostic:
    code: str
    message: str
    span: Span
    phase: str = "check"
    severity: str | None = None
    labels: list[tuple[Span, str]] = field(default_factory=list)
    expected: dict[str, Any] | None = None
    actual: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    related: list[dict[str, str]] = field(default_factory=list)
    rule: str = ""

    def __post_init__(self) -> None:
        if self.severity is None:
            self.severity = "error" if self.code.startswith("E-") else "warning"

    @property
    def diag_id(self) -> str:
        p = self.span
        key = f"{self.code}\n{p.file.file_hash}\n{p.start}:{p.end}\n{p.snippet_hash()}"
        return "D-" + digest_text(key)[3:][:12]

    def sort_key(self) -> tuple:
        sev = 0 if self.severity == "error" else 1 if self.severity == "warning" else 2
        phase_order = {
            "lex": 0, "parse": 1, "resolve": 2, "check": 3, "refine": 4,
            "build": 5, "patch": 6, "policy": 7, "runtime": 8,
        }.get(self.phase, 9)
        return (sev, phase_order, self.span.file.path, self.span.start,
                self.span.end, self.code, self.diag_id)

    def primary_json(self) -> dict[str, Any]:
        p = self.span
        return {
            "file": p.file.path,
            "file_hash": p.file.file_hash,
            "range": {"start": p.start, "end": p.end},
            "snippet": p.snippet(),
            "snippet_hash": p.snippet_hash(),
        }

    def to_json(self) -> dict[str, Any]:
        obj: dict[str, Any] = {
            "schema": "sigil.diag/1",
            "id": self.diag_id,
            "code": self.code,
            "severity": self.severity,
            "phase": self.phase,
            "message": self.message,
            "primary": self.primary_json(),
            "docs": {"url": f"sigil-doc://codes/{self.code}", "anchor": self.code},
            "provenance": {"tool": TOOL, "rule": self.rule or self.code},
        }
        if self.labels:
            obj["labels"] = [
                {
                    "file": sp.file.path,
                    "file_hash": sp.file.file_hash,
                    "range": {"start": sp.start, "end": sp.end},
                    "message": msg,
                }
                for sp, msg in self.labels
            ]
        if self.expected is not None:
            obj["expected"] = self.expected
        if self.actual is not None:
            obj["actual"] = self.actual
        if self.notes:
            obj["notes"] = self.notes
        if self.fixes:
            obj["fixes"] = [f.to_json() for f in self.fixes]
        if self.related:
            obj["related"] = self.related
        return obj


class DiagBag:
    def __init__(self) -> None:
        self.diags: list[Diagnostic] = []

    def add(self, diag: Diagnostic) -> None:
        self.diags.append(diag)

    def extend(self, diags: list[Diagnostic]) -> None:
        self.diags.extend(diags)

    def sorted(self) -> list[Diagnostic]:
        return sorted(self.diags, key=lambda d: d.sort_key())

    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diags if d.severity == "error"]

    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diags if d.severity == "warning"]

    def has_errors(self) -> bool:
        return any(d.severity == "error" for d in self.diags)


def span_json(span: Span) -> dict[str, Any]:
    return {
        "file": span.file.path,
        "file_hash": span.file.file_hash,
        "range": {"start": span.start, "end": span.end},
        "snippet": span.snippet(),
        "snippet_hash": span.snippet_hash(),
    }
