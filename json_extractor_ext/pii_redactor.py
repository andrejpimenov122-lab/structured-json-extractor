"""Deterministic, reversible PII pseudonymizer for LLM prompts and responses."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

# Priority order when candidate spans overlap (lower number wins).
_CATEGORY_PRIORITY: dict[str, int] = {
    "BEARER": 0,
    "EMAIL": 1,
    "IBAN": 2,
    "IPV4": 3,
    "PHONE": 4,
}

_BEARER_RE = re.compile(
    r"\b[Bb]earer[ \t]+(?:"
    r"(?=[A-Za-z0-9\-._~+/]*[0-9._~+/=-])[A-Za-z0-9\-._~+/]{6,}=*"
    r"|[A-Za-z0-9\-._~+/]{16,}=*"
    r")(?<!\.)"
)

_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)

_IBAN_RE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b"
)

_IPV4_RE = re.compile(
    r"(?<!\d\.)(?<!\d)"
    r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?!\.\d)(?!\d)"
)

_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9_+])(?:"
    r"\+\d{7,15}"
    r"|"
    r"(?:\+\d{1,3}[\s.-]?)?"
    r"(?:\(\d{1,4}\)[\s.-]?|\d{1,4}[\s.-])"
    r"\d{2,4}(?:[\s.-]?\d{2,4}){1,3}"
    r")(?![A-Za-z0-9_-])"
)

_DATE_LIKE_RE = re.compile(r"^(?:\d{4}[-./]\d{2}[-./]\d{2}|\d{2}[-./]\d{2}[-./]\d{4})$")


@dataclass(frozen=True)
class _SpanMatch:
    start: int
    end: int
    category: str
    value: str


def _is_valid_iban(candidate: str) -> bool:
    compact = candidate.replace(" ", "")
    return 15 <= len(compact) <= 34 and any(ch.isdigit() for ch in compact[4:])


def _is_valid_phone(candidate: str) -> bool:
    if _DATE_LIKE_RE.match(candidate):
        return False
    digit_count = sum(ch.isdigit() for ch in candidate)
    return 7 <= digit_count <= 15


_DETECTORS: tuple[tuple[str, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    ("BEARER", _BEARER_RE, None),
    ("EMAIL", _EMAIL_RE, None),
    ("IBAN", _IBAN_RE, _is_valid_iban),
    ("IPV4", _IPV4_RE, None),
    ("PHONE", _PHONE_RE, _is_valid_phone),
)


def _collect_non_overlapping_matches(text: str) -> list[_SpanMatch]:
    candidates: list[_SpanMatch] = []
    for category, pattern, validator in _DETECTORS:
        for match in pattern.finditer(text):
            value = match.group(0)
            if validator is not None and not validator(value):
                continue
            candidates.append(
                _SpanMatch(
                    start=match.start(),
                    end=match.end(),
                    category=category,
                    value=value,
                )
            )

    # Sort by earliest start, then longest span, then category priority.
    candidates.sort(
        key=lambda m: (m.start, -(m.end - m.start), _CATEGORY_PRIORITY[m.category])
    )

    selected: list[_SpanMatch] = []
    cursor = 0
    for cand in candidates:
        if cand.start >= cursor:
            selected.append(cand)
            cursor = cand.end
    return selected


def redact_pii(text: str) -> tuple[str, dict[str, str]]:
    """Deterministically mask PII in *text* with reversible placeholders.

    Masks emails (``[EMAIL_1]``), phone numbers (``[PHONE_1]``), IPv4
    addresses (``[IPV4_1]``), IBANs (``[IBAN_1]``), and bearer tokens
    (``[BEARER_1]``). Repeated occurrences of the same value reuse the same
    placeholder.

    Returns:
        A ``(redacted_text, mapping)`` tuple where ``mapping`` maps each
        placeholder back to its original value.
    """
    if not text:
        return text, {}

    matches = _collect_non_overlapping_matches(text)
    if not matches:
        return text, {}

    counts: dict[str, int] = {}
    value_to_placeholder: dict[tuple[str, str], str] = {}
    mapping: dict[str, str] = {}

    parts: list[str] = []
    last_idx = 0
    for match in matches:
        key = (match.category, match.value)
        placeholder = value_to_placeholder.get(key)
        if placeholder is None:
            next_num = counts.get(match.category, 0) + 1
            counts[match.category] = next_num
            placeholder = f"[{match.category}_{next_num}]"
            value_to_placeholder[key] = placeholder
            mapping[placeholder] = match.value

        parts.append(text[last_idx:match.start])
        parts.append(placeholder)
        last_idx = match.end

    parts.append(text[last_idx:])
    return "".join(parts), mapping


def restore_pii(redacted_text: str, mapping: dict[str, str]) -> str:
    """Restore placeholders in *redacted_text* using *mapping*.

    Performs a single-pass replacement so restored values containing
    placeholder-like strings or shared prefixes (e.g. ``[EMAIL_1]`` vs
    ``[EMAIL_10]``) are never corrupted.
    """
    if not redacted_text or not mapping:
        return redacted_text

    ordered_keys = sorted(mapping.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(k) for k in ordered_keys))
    return pattern.sub(lambda m: mapping[m.group(0)], redacted_text)
