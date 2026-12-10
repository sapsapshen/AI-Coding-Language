"""Deterministic hashing helpers.

The design specifies BLAKE3. The MVP has no third-party dependencies, so we
use BLAKE2b-256 as a deterministic stand-in and keep the protocol prefix
``b3:`` (the JSON schemas require that pattern). This is recorded in
IMPLEMENTATION-NOTES.md; do not treat these digests as interoperable with
BLAKE3 tooling.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

HASH_ALGO = "blake2b-256-mvp"


def canon_json(obj: Any) -> str:
    """Canonical JSON used for hashing/artifacts (sorted keys, compact)."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_bytes(data: bytes) -> str:
    return "b3:" + hashlib.blake2b(data, digest_size=32).hexdigest()


def digest_text(text: str) -> str:
    return digest_bytes(text.encode("utf-8"))


def digest_json(obj: Any) -> str:
    return digest_text(canon_json(obj))


def short_hash(text: str, n: int = 12) -> str:
    return digest_text(text)[3:][:n]
