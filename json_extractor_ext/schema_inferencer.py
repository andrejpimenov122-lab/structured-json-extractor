"""Infer JSON Schema Draft 2020-12 definitions from sample records, CSV, or Markdown tables."""

from __future__ import annotations

import csv
import datetime
import io
import math
import re
from collections.abc import Sequence

DRAFT_2020_12_SCHEMA = "https://json-schema.org/draft/2020-12/schema"

ISO_DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
ISO_DATETIME_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$"
)
ISO_DATE_OR_DATETIME_PATTERN = (
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)

_ISO_DATE_RE = re.compile(ISO_DATE_PATTERN)
_ISO_DATETIME_RE = re.compile(ISO_DATETIME_PATTERN)
_INT_CELL_RE = re.compile(r"^[+-]?(?:0|[1-9]\d*)$")
_FLOAT_CELL_RE = re.compile(
    r"^[+-]?(?:(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)$"
)
_MD_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")

_NULL_TOKENS = frozenset({"", "null", "none", "na", "n/a", "nil"})
_TYPE_ORDER = ("boolean", "integer", "number", "string", "array", "object", "null")

__all__ = [
    "DRAFT_2020_12_SCHEMA",
    "ISO_DATE_PATTERN",
    "ISO_DATETIME_PATTERN",
    "ISO_DATE_OR_DATETIME_PATTERN",
    "infer_json_schema_from_samples",
    "infer_json_schema_from_csv",
    "infer_json_schema_from_markdown_table",
    "parse_csv_records",
    "parse_markdown_table_records",
]


def _is_iso_date(value: str) -> bool:
    """Return True if ``value`` is a valid ISO 8601 calendar date (YYYY-MM-DD)."""
    if not _ISO_DATE_RE.match(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_iso_datetime(value: str) -> bool:
    """Return True if ``value`` is a valid ISO 8601 date-time string."""
    if not _ISO_DATETIME_RE.match(value):
        return False
    try:
        datetime.datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _json_type_of(value: object) -> str:
    """Map a Python value to its JSON Schema Draft 2020-12 primitive type name."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError(f"Non-finite float value {value!r} cannot be represented in JSON")
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise TypeError(f"Unsupported sample value type: {type(value).__name__}")


def _normalize_types(observed_types: set[str]) -> str | list[str]:
    """Normalize a set of JSON Schema types into a Draft 2020-12 ``type`` value.

    Widens ``integer`` + ``number`` to ``number`` and orders union types
    deterministically with ``null`` placed last.
    """
    normalized = set(observed_types)
    if "integer" in normalized and "number" in normalized:
        normalized.discard("integer")
    ordered = [t for t in _TYPE_ORDER if t in normalized]
    if len(ordered) == 1:
        return ordered[0]
    return ordered


def _infer_string_constraints(
    string_values: list[str],
    *,
    is_nullable: bool,
    max_enum_values: int,
    max_enum_ratio: float,
    min_enum_samples: int,
) -> dict:
    """Infer ISO date/date-time patterns or enum constraints for observed strings."""
    if not string_values:
        return {}

    all_dates = all(_is_iso_date(v) for v in string_values)
    if all_dates:
        return {"format": "date", "pattern": ISO_DATE_PATTERN}

    all_datetimes = all(_is_iso_datetime(v) for v in string_values)
    if all_datetimes:
        return {"format": "date-time", "pattern": ISO_DATETIME_PATTERN}

    if all(_is_iso_date(v) or _is_iso_datetime(v) for v in string_values):
        return {"pattern": ISO_DATE_OR_DATETIME_PATTERN}

    unique_values = sorted(set(string_values))
    sample_count = len(string_values)
    unique_count = len(unique_values)

    is_enum_candidate = (
        sample_count >= min_enum_samples
        and 1 <= unique_count <= max_enum_values
        and unique_count < sample_count
        and (unique_count / sample_count) <= max_enum_ratio
        and all(len(v) <= 64 and "\n" not in v and "\r" not in v for v in unique_values)
    )
    if is_enum_candidate:
        enum_values: list[object] = list(unique_values)
        if is_nullable:
            enum_values.append(None)
        return {"enum": enum_values}

    return {}


def _infer_value_schema(
    values: Sequence[object],
    *,
    max_enum_values: int,
    max_enum_ratio: float,
    min_enum_samples: int,
) -> dict:
    """Infer a Draft 2020-12 subschema from a sequence of sample values."""
    if not values:
        return {}

    observed_types: set[str] = set()
    string_values: list[str] = []
    object_values: list[dict] = []
    array_items: list[object] = []

    for value in values:
        jtype = _json_type_of(value)
        observed_types.add(jtype)
        if jtype == "string":
            assert isinstance(value, str)
            string_values.append(value)
        elif jtype == "object":
            assert isinstance(value, dict)
            object_values.append(value)
        elif jtype == "array":
            assert isinstance(value, list)
            array_items.extend(value)

    schema: dict = {"type": _normalize_types(observed_types)}
    is_nullable = "null" in observed_types
    non_null_types = observed_types - {"null"}

    if non_null_types == {"string"}:
        schema.update(
            _infer_string_constraints(
                string_values,
                is_nullable=is_nullable,
                max_enum_values=max_enum_values,
                max_enum_ratio=max_enum_ratio,
                min_enum_samples=min_enum_samples,
            )
        )

    if object_values:
        obj_schema = _infer_object_properties(
            object_values,
            max_enum_values=max_enum_values,
            max_enum_ratio=max_enum_ratio,
            min_enum_samples=min_enum_samples,
        )
        schema["properties"] = obj_schema["properties"]
        schema["required"] = obj_schema["required"]

    if "array" in observed_types and array_items:
        schema["items"] = _infer_value_schema(
            array_items,
            max_enum_values=max_enum_values,
            max_enum_ratio=max_enum_ratio,
            min_enum_samples=min_enum_samples,
        )

    return schema


def _infer_object_properties(
    records: Sequence[dict],
    *,
    max_enum_values: int,
    max_enum_ratio: float,
    min_enum_samples: int,
) -> dict:
    """Infer ``properties`` and ``required`` for a sequence of dict records."""
    field_values: dict[str, list[object]] = {}
    presence_counts: dict[str, int] = {}

    for idx, record in enumerate(records):
        if not isinstance(record, dict):
            raise TypeError(
                f"Record at index {idx} must be a dict, got {type(record).__name__}"
            )
        for key, value in record.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"Record key at index {idx} must be a str, got {type(key).__name__}"
                )
            if key not in field_values:
                field_values[key] = []
                presence_counts[key] = 0
            field_values[key].append(value)
            presence_counts[key] += 1

    total_records = len(records)
    properties: dict[str, dict] = {}
    required: list[str] = []

    for key, values in field_values.items():
        properties[key] = _infer_value_schema(
            values,
            max_enum_values=max_enum_values,
            max_enum_ratio=max_enum_ratio,
            min_enum_samples=min_enum_samples,
        )
        if total_records > 0 and presence_counts[key] == total_records:
            required.append(key)

    return {"properties": properties, "required": required}


def infer_json_schema_from_samples(
    records: list[dict],
    title: str = "InferredRecord",
    *,
    max_enum_values: int = 10,
    max_enum_ratio: float = 0.75,
    min_enum_samples: int = 2,
) -> dict:
    """Infer a JSON Schema Draft 2020-12 object schema from sample record dicts.

    Infers primitive and union types (including widening ``integer`` + ``number``
    to ``number``), ``required`` keys (keys present in every record), nullable
    fields (``["<type>", "null"]``), low-cardinality string ``enum`` constraints,
    ISO 8601 ``date`` / ``date-time`` formats and regex patterns, nested object
    ``properties``, and array ``items``.

    Args:
        records: List of sample record dictionaries.
        title: Title to assign to the root JSON Schema.
        max_enum_values: Maximum distinct values allowed for enum inference.
        max_enum_ratio: Maximum ``unique / sample_count`` ratio for enum inference.
        min_enum_samples: Minimum non-null string samples required for enum inference.

    Returns:
        A JSON Schema Draft 2020-12 dictionary.
    """
    if isinstance(records, (str, bytes, dict)) or not isinstance(records, Sequence):
        raise TypeError(f"records must be a list of dicts, got {type(records).__name__}")
    if not isinstance(title, str):
        raise TypeError(f"title must be a str, got {type(title).__name__}")

    object_part = _infer_object_properties(
        records,
        max_enum_values=max_enum_values,
        max_enum_ratio=max_enum_ratio,
        min_enum_samples=min_enum_samples,
    )
    return {
        "$schema": DRAFT_2020_12_SCHEMA,
        "title": title,
        "type": "object",
        "properties": object_part["properties"],
        "required": object_part["required"],
    }


def _coerce_cell_value(raw: str | None) -> object:
    """Convert a raw CSV or Markdown table cell string into a typed Python value."""
    if raw is None:
        return None
    text = raw.strip()
    lower = text.lower()
    if lower in _NULL_TOKENS:
        return None
    if lower == "true":
        return True
    if lower == "false":
        return False
    if _INT_CELL_RE.match(text):
        return int(text)
    if _FLOAT_CELL_RE.match(text):
        num = float(text)
        if not (math.isnan(num) or math.isinf(num)):
            return num
    return text


def parse_csv_records(
    csv_text: str,
    *,
    delimiter: str = ",",
    coerce_types: bool = True,
) -> list[dict]:
    """Parse CSV text with a header row into a list of record dictionaries."""
    if not isinstance(csv_text, str):
        raise TypeError(f"csv_text must be a str, got {type(csv_text).__name__}")
    if not csv_text.strip():
        return []

    reader = csv.DictReader(io.StringIO(csv_text.strip()), delimiter=delimiter)
    if not reader.fieldnames:
        return []

    headers = [h.strip() for h in reader.fieldnames if h is not None and h.strip()]
    if not headers:
        return []

    records: list[dict] = []
    for row in reader:
        record: dict[str, object] = {}
        for raw_key, raw_val in row.items():
            if raw_key is None:
                continue
            key = raw_key.strip()
            if not key:
                continue
            if coerce_types:
                record[key] = _coerce_cell_value(raw_val)
            else:
                record[key] = None if raw_val is None else raw_val.strip()
        records.append(record)
    return records


def _split_markdown_row(line: str) -> list[str]:
    """Split a Markdown table row into stripped cells, honoring escaped pipes."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]

    cells: list[str] = []
    current: list[str] = []
    i = 0
    length = len(stripped)
    while i < length:
        ch = stripped[i]
        if ch == "\\" and i + 1 < length and stripped[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def _is_markdown_separator(cells: list[str]) -> bool:
    """Return True if parsed cells form a valid GFM table header separator row."""
    return bool(cells) and all(_MD_SEPARATOR_CELL_RE.match(cell) for cell in cells)


def parse_markdown_table_records(
    markdown_text: str,
    *,
    coerce_types: bool = True,
) -> list[dict]:
    """Parse the first GitHub-Flavored Markdown table into a list of record dicts."""
    if not isinstance(markdown_text, str):
        raise TypeError(
            f"markdown_text must be a str, got {type(markdown_text).__name__}"
        )

    lines = [line for line in markdown_text.splitlines() if line.strip()]
    header_idx: int | None = None
    headers: list[str] = []

    for idx in range(len(lines) - 1):
        if "|" not in lines[idx] or "|" not in lines[idx + 1]:
            continue
        candidate_headers = _split_markdown_row(lines[idx])
        candidate_sep = _split_markdown_row(lines[idx + 1])
        if (
            candidate_headers
            and len(candidate_headers) == len(candidate_sep)
            and _is_markdown_separator(candidate_sep)
        ):
            header_idx = idx
            headers = candidate_headers
            break

    if header_idx is None:
        return []

    records: list[dict] = []
    for line in lines[header_idx + 2 :]:
        if "|" not in line:
            break
        cells = _split_markdown_row(line)
        record: dict[str, object] = {}
        for col_idx, header in enumerate(headers):
            raw_val: str | None = cells[col_idx] if col_idx < len(cells) else None
            if coerce_types:
                record[header] = _coerce_cell_value(raw_val)
            else:
                record[header] = raw_val
        records.append(record)
    return records


def infer_json_schema_from_csv(
    csv_text: str,
    title: str = "InferredRecord",
    *,
    delimiter: str = ",",
    coerce_types: bool = True,
) -> dict:
    """Parse CSV text and infer a Draft 2020-12 JSON Schema from its rows."""
    records = parse_csv_records(
        csv_text, delimiter=delimiter, coerce_types=coerce_types
    )
    return infer_json_schema_from_samples(records, title=title)


def infer_json_schema_from_markdown_table(
    markdown_text: str,
    title: str = "InferredRecord",
    *,
    coerce_types: bool = True,
) -> dict:
    """Parse a Markdown table and infer a Draft 2020-12 JSON Schema from its rows."""
    records = parse_markdown_table_records(
        markdown_text, coerce_types=coerce_types
    )
    return infer_json_schema_from_samples(records, title=title)
