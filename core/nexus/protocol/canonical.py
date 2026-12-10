"""Deterministic serialization for signed content.

Rules (mirrored by every platform implementation, see docs/PROTOCOL.md):
  * JSON, UTF-8, object keys sorted by Unicode code point, no insignificant whitespace.
  * Allowed value types: object, array, string, integer (|n| < 2**53), true, false, null.
  * Floats are forbidden in signed content - coordinates are integers in 1e-7 degrees,
    confidences are integers in permille. This removes float-formatting ambiguity
    between Python, Kotlin and JavaScript.
  * Strings must be valid Unicode without lone surrogates.
"""
from __future__ import annotations

import json
from typing import Any

MAX_SAFE_INT = 2**53 - 1
MAX_DEPTH = 16


class CanonicalError(ValueError):
    pass


def _check(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise CanonicalError("nesting too deep")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INT:
            raise CanonicalError("integer out of safe range")
        return
    if isinstance(value, float):
        raise CanonicalError("floats are not allowed in signed content")
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:  # lone surrogate
            raise CanonicalError("invalid unicode string") from exc
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _check(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError("object keys must be strings")
            _check(item, depth + 1)
        return
    raise CanonicalError(f"unsupported type {type(value).__name__}")


def canonical_bytes(value: Any) -> bytes:
    _check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")
