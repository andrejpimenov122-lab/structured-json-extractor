"""Score extracted JSON values against their source text and schema."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from .schema_validator_ext import validate_draft2020


def _field_values(value: object, pointer: str) -> Iterator[tuple[str, object]]:
    """Yield leaf values at escaped JSON Pointers."""
    if isinstance(value, dict) and value:
        for key, child in value.items():
            token = key.replace("~", "~0").replace("/", "~1")
            yield from _field_values(child, f"{pointer}/{token}")
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _field_values(child, f"{pointer}/{index}")
    else:
        yield pointer, value


def _find_anchor(value: object, source_text: str) -> dict | None:
    if isinstance(value, str):
        words = value.split()
        if not words:
            return None
        pattern = r"\s+".join(re.escape(word) for word in words)
        if re.match(r"\w", words[0][0]):
            pattern = r"(?<!\w)" + pattern
        if re.match(r"\w", words[-1][-1]):
            pattern += r"(?!\w)"
    elif isinstance(value, (dict, list)):
        pattern = r"\{\s*\}" if isinstance(value, dict) else r"\[\s*\]"
    else:
        try:
            literal = json.dumps(value, allow_nan=False)
        except ValueError:
            return None
        pattern = r"(?<!\w)" + re.escape(literal) + r"(?!\w)"
        if type(value) in (int, float):
            # Reject fragments of signed, decimal, or grouped numbers.
            pattern = r"(?<![+-])(?<!\d[.,])" + pattern + r"(?![.,]\d)"

    match = re.search(pattern, source_text, re.IGNORECASE)
    if match is None:
        return None
    return {"raw": match.group(), "start": match.start(), "end": match.end()}


def score_extraction_confidence(
    extracted: dict,
    source_text: str,
    schema: dict,
    repairs_applied: list[str] | None = None,
) -> dict:
    """Return a confidence score, source anchors, and schema validation errors.

    ``field_scores`` maps JSON Pointers to an ``anchored`` flag and an ``anchor``.
    Each scalar or empty container gets a record. An anchor contains the first
    matching source span with zero-based, end-exclusive character offsets.
    Strings match regardless of case and whitespace runs. Other values match
    their JSON spelling, with optional whitespace inside empty containers.

    Confidence is the number of anchored values divided by the number of leaf
    values plus validation errors, then multiplied by 0.95 for each repair.
    An extraction with no fields scores zero.
    """
    if not isinstance(extracted, dict):
        raise TypeError("extracted must be a dict")
    if not isinstance(source_text, str):
        raise TypeError("source_text must be a str")
    if not isinstance(schema, dict):
        raise TypeError("schema must be a dict")

    validation_errors = validate_draft2020(extracted, schema)
    field_scores = {}
    anchored_count = 0
    for pointer, value in _field_values(extracted, ""):
        if not pointer:
            continue
        anchor = _find_anchor(value, source_text)
        anchored = anchor is not None
        field_scores[pointer] = {"anchored": anchored, "anchor": anchor}
        anchored_count += anchored

    total = len(field_scores) + len(validation_errors)
    confidence = anchored_count / total if total else 0.0
    confidence *= 0.95 ** len(repairs_applied or ())
    return {
        "overall_confidence": confidence,
        "field_scores": field_scores,
        "validation_errors": validation_errors,
    }
