"""Malformed LLM JSON repair utilities using only the Python standard library."""

from __future__ import annotations

import json
import re

_FENCE_RE = re.compile(
    r"^\s*```(?:json|JSON)?\s*\n(.*?)(?:\n\s*```\s*$|\s*```\s*$)",
    re.DOTALL,
)
_UNCLOSED_FENCE_RE = re.compile(
    r"^\s*```(?:json|JSON)?\s*\n(.*)$",
    re.DOTALL,
)
_INLINE_FENCE_RE = re.compile(
    r"```(?:json|JSON)?\s*\n(.*?)\n?\s*```",
    re.DOTALL,
)

_PYTHON_LITERALS: dict[str, str] = {
    "True": "true",
    "False": "false",
    "None": "null",
}


def _strip_markdown_fences(text: str) -> tuple[str, bool]:
    """Extract content from markdown code fences if present."""
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    if match:
        return match.group(1), True

    match = _INLINE_FENCE_RE.search(stripped)
    if match:
        # Only treat as outer fence if it appears before the first JSON opener.
        first_brace = min(
            (idx for idx in (stripped.find("{"), stripped.find("[")) if idx != -1),
            default=-1,
        )
        if first_brace == -1 or match.start() < first_brace:
            return match.group(1), True

    match = _UNCLOSED_FENCE_RE.match(stripped)
    if match:
        return match.group(1), True

    return text, False


def _trim_leading_text(text: str) -> tuple[str, bool]:
    """Drop prose before the first '{' or '[' when present."""
    openers = [idx for idx in (text.find("{"), text.find("[")) if idx != -1]
    if not openers:
        return text, False
    start = min(openers)
    if start == 0:
        return text, False
    prefix = text[:start]
    return text[start:], bool(prefix.strip())


def _convert_single_quoted_string(text: str, start: int) -> tuple[str, int]:
    """Convert a single-quoted string starting at `start` to a JSON double-quoted string."""
    n = len(text)
    out: list[str] = ['"']
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "'":
                out.append("'")
            elif nxt == '"':
                out.append('\\"')
            else:
                out.append(ch)
                out.append(nxt)
            i += 2
        elif ch == '"':
            out.append('\\"')
            i += 1
        elif ch == "'":
            out.append('"')
            i += 1
            return "".join(out), i
        else:
            out.append(ch)
            i += 1
    # Unterminated single-quoted string: close it cleanly.
    out.append('"')
    return "".join(out), i


def _copy_double_quoted_string(text: str, start: int) -> tuple[str, int, bool]:
    """Copy a double-quoted JSON string starting at `start`."""
    n = len(text)
    out: list[str] = ['"']
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            out.append(ch)
            out.append(text[i + 1])
            i += 2
        elif ch == '"':
            out.append('"')
            i += 1
            return "".join(out), i, False
        else:
            out.append(ch)
            i += 1
    out.append('"')
    return "".join(out), i, True


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _scan_and_normalize(text: str, repairs: list[str]) -> tuple[str, list[str]]:
    """Run string-aware normalization: quotes, comments, Python literals, and bracket tracking."""
    n = len(text)
    out: list[str] = []
    stack: list[str] = []
    saw_root = False
    i = 0

    def record(tag: str) -> None:
        if tag not in repairs:
            repairs.append(tag)

    while i < n:
        ch = text[i]

        if ch == '"':
            segment, i, was_unclosed = _copy_double_quoted_string(text, i)
            out.append(segment)
            if was_unclosed:
                record("closed_unterminated_string")
            continue

        if ch == "'":
            segment, i = _convert_single_quoted_string(text, i)
            out.append(segment)
            record("converted_single_quotes")
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            record("removed_comments")
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue

        if ch in ("T", "F", "N"):
            matched = False
            for py_lit, json_lit in _PYTHON_LITERALS.items():
                end = i + len(py_lit)
                if text.startswith(py_lit, i):
                    prev_ok = i == 0 or not _is_ident_char(text[i - 1])
                    next_ok = end == n or not _is_ident_char(text[end])
                    if prev_ok and next_ok:
                        out.append(json_lit)
                        record("normalized_python_literals")
                        i = end
                        matched = True
                        break
            if matched:
                continue

        if ch == "{":
            saw_root = True
            stack.append("}")
            out.append(ch)
            i += 1
            continue

        if ch == "[":
            saw_root = True
            stack.append("]")
            out.append(ch)
            i += 1
            continue

        if ch in ("}", "]"):
            if stack and stack[-1] == ch:
                stack.pop()
                out.append(ch)
            elif ch in stack:
                while stack and stack[-1] != ch:
                    out.append(stack.pop())
                    record("closed_unclosed_brackets")
                if stack and stack[-1] == ch:
                    stack.pop()
                out.append(ch)
            else:
                out.append(ch)
            i += 1
            if saw_root and not stack:
                if text[i:].strip():
                    record("trimmed_trailing_text")
                break
            continue

        out.append(ch)
        i += 1

    return "".join(out), stack


def _remove_trailing_commas(text: str) -> tuple[str, bool]:
    """Remove commas immediately preceding '}' or ']' outside string literals."""
    n = len(text)
    out: list[str] = []
    removed = False
    i = 0

    while i < n:
        ch = text[i]
        if ch == '"':
            segment, i, _ = _copy_double_quoted_string(text, i)
            out.append(segment)
            continue

        if ch == ",":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] in ("}", "]"):
                removed = True
                i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out), removed


def repair_llm_json(raw: str) -> tuple[object, list[str]]:
    """Repair common LLM-induced JSON malformations and return `(parsed_obj, repairs)`.

    Fixes markdown code fences, leading/trailing prose, `//` line comments,
    trailing commas, Python `True`/`False`/`None` literals, single-quoted
    strings, and unclosed trailing brackets or braces.
    """
    if not isinstance(raw, str):
        raise TypeError("raw must be a str")

    try:
        return json.loads(raw), []
    except json.JSONDecodeError:
        pass

    repairs: list[str] = []

    text, fenced = _strip_markdown_fences(raw)
    if fenced:
        repairs.append("stripped_markdown_fences")

    text, had_leading = _trim_leading_text(text)
    if had_leading:
        repairs.append("trimmed_leading_text")

    text, stack = _scan_and_normalize(text, repairs)

    if stack:
        text += "".join(reversed(stack))
        repairs.append("closed_unclosed_brackets")

    text, had_trailing_commas = _remove_trailing_commas(text)
    if had_trailing_commas:
        repairs.append("removed_trailing_commas")

    parsed = json.loads(text)
    return parsed, repairs
