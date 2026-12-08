"""Single-pass JSONL processing with repair, deduplication and dead letters."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from time import perf_counter
from typing import Any

from .json_repair import repair_llm_json

__all__ = ["process_jsonl_lines"]


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", errors="surrogatepass")).hexdigest()


def process_jsonl_lines(
    lines: Iterable[str], extractor_fn: Callable[[Any], Any]
) -> dict:
    """Parse and extract records from a single-pass iterable of JSON lines.

    ``extractor_fn`` receives each unique *parsed JSON value*, including scalar
    values, and its return value is appended unchanged to ``results``. Invalid
    JSON is passed through :func:`repair_llm_json` before extraction.

    Deduplication uses SHA-256 of canonical JSON (sorted object keys, compact
    separators, unescaped Unicode). Whitespace, object-key order and repaired
    syntax therefore do not distinguish otherwise identical records. Array
    order and number spelling after parsing remain significant. Failed parses
    are deduplicated by stripped raw text in a separate hash namespace. A record
    is considered seen even if extraction fails; duplicates are not retried.

    The returned dictionary contains ``results``, ``dead_letters`` and ``stats``.
    Dead letters retain the original line, its one-based physical line number,
    content hash, failure stage, exception type and message. Blank lines count
    toward ``total_lines`` but are skipped. ``repaired`` counts unique repaired
    records, including those whose extraction fails. Throughput is physical
    input lines per elapsed second. Memory is proportional to unique hashes and
    accumulated outputs, while the input is never materialized in advance.

    Ordinary per-record exceptions are captured; cancellation exceptions and
    errors raised by the input iterator propagate to the caller. A noncallable
    extractor is rejected before consuming input.
    """
    if not callable(extractor_fn):
        raise TypeError("extractor_fn must be callable")

    started = perf_counter()
    results: list[Any] = []
    dead_letters: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    stats = {
        "total_lines": 0,
        "blank_lines": 0,
        "duplicates": 0,
        "processed": 0,
        "repaired": 0,
        "failed": 0,
    }

    def capture(line_number: int, raw: Any, digest: str | None,
                stage: str, error: Exception) -> None:
        dead_letters.append({
            "line_number": line_number,
            "raw_line": raw,
            "content_hash": digest,
            "stage": stage,
            "error_type": type(error).__name__,
            "error": str(error),
        })
        stats["failed"] += 1

    for line_number, raw in enumerate(lines, start=1):
        stats["total_lines"] += 1
        if not isinstance(raw, str):
            capture(line_number, raw, None, "input",
                    TypeError("each JSONL line must be a str"))
            continue
        text = raw.strip()
        if not text:
            stats["blank_lines"] += 1
            continue

        repairs: list[str] = []
        try:
            try:
                record = json.loads(text)
            except json.JSONDecodeError:
                record, repairs = repair_llm_json(text)
            canonical = json.dumps(record, sort_keys=True, ensure_ascii=False,
                                   separators=(",", ":"))
            digest = _content_hash(canonical)
        except Exception as error:
            digest = _content_hash(text)
            key = ("raw", digest)
            if key in seen:
                stats["duplicates"] += 1
                continue
            seen.add(key)
            capture(line_number, raw, digest, "parse", error)
            continue

        key = ("json", digest)
        if key in seen:
            stats["duplicates"] += 1
            continue
        seen.add(key)
        if repairs:
            stats["repaired"] += 1
        try:
            result = extractor_fn(record)
        except Exception as error:
            capture(line_number, raw, digest, "extract", error)
            continue
        results.append(result)
        stats["processed"] += 1

    elapsed = max(perf_counter() - started, 0.0)
    stats["elapsed_seconds"] = elapsed
    stats["lines_per_second"] = stats["total_lines"] / elapsed if elapsed else 0.0
    return {"results": results, "dead_letters": dead_letters, "stats": stats}
