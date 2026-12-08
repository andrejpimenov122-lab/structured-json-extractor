"""RFC 8785-inspired JSON serialization and reproducible UTF-8 content hashes.

Objects use UTF-16 key ordering, strings retain their Unicode spelling, and
finite floats use shortest round-trip digits with ECMAScript-style formatting.
This is not a complete IEEE-754 JCS implementation: Python integers retain their
exact value (including large integers), and float digits come from Python repr.
Only JSON data types are accepted; tuples and arbitrary objects are rejected.
"""

from __future__ import annotations

import hashlib
import json
import math

__all__ = ["canonicalize_json", "content_sha256"]


def _quote(value: str) -> str:
    # Surrogates are not Unicode scalar values and cannot be emitted as UTF-8.
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("JSON strings must not contain surrogate code points")
    return json.dumps(value, ensure_ascii=False)


def _float_text(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("NaN and infinity are not valid JSON numbers")
    if value == 0:
        return "0"

    sign = "-" if value < 0 else ""
    mantissa, _, exponent_text = repr(abs(value)).lower().partition("e")
    exponent = int(exponent_text) if exponent_text else 0
    whole, _, fraction = mantissa.partition(".")
    digits = whole + fraction
    point = len(whole) + exponent
    leading_zeros = len(digits) - len(digits.lstrip("0"))
    digits = digits.lstrip("0").rstrip("0")
    point -= leading_zeros

    # ECMAScript uses decimal notation for 1e-6 <= abs(value) < 1e21.
    if 0 < point <= 21:
        if point >= len(digits):
            return sign + digits + "0" * (point - len(digits))
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * (-point) + digits

    scientific_exponent = point - 1
    coefficient = digits[0]
    if len(digits) > 1:
        coefficient += "." + digits[1:]
    return sign + coefficient + "e" + format(scientific_exponent, "+d")


def canonicalize_json(obj: object) -> str:
    """Return compact, deterministic JSON without modifying *obj*.

    Accept null, booleans, strings, integers, finite floats, lists, and dicts
    with string keys. Raise TypeError for unsupported types or non-string keys,
    and ValueError for non-finite floats, surrogate strings, or container cycles.
    Repeated references to an acyclic container are allowed. Array order and
    Unicode normalization are preserved.
    """
    active: set[int] = set()

    def encode(value: object) -> str:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, str):
            return _quote(value)
        if isinstance(value, int):
            return str(int(value))
        if isinstance(value, float):
            return _float_text(float(value))
        if not isinstance(value, (dict, list)):
            raise TypeError(f"Unsupported JSON type: {type(value).__name__}")

        identity = id(value)
        if identity in active:
            raise ValueError("Circular reference in JSON data")
        active.add(identity)
        try:
            if isinstance(value, list):
                return "[" + ",".join(encode(item) for item in value) + "]"
            quoted_keys: dict[str, str] = {}
            for key in value:
                if not isinstance(key, str):
                    raise TypeError("JSON object keys must be strings")
                quoted_keys[key] = _quote(key)
            keys = sorted(quoted_keys, key=lambda key: key.encode("utf-16-be"))
            return "{" + ",".join(
                quoted_keys[key] + ":" + encode(value[key]) for key in keys
            ) + "}"
        finally:
            active.remove(identity)

    return encode(obj)


def content_sha256(obj: object) -> str:
    """Return the lowercase SHA-256 hex digest of canonical JSON UTF-8 bytes."""
    return hashlib.sha256(canonicalize_json(obj).encode("utf-8")).hexdigest()
