"""Unit tests for json_extractor_ext.schema_inferencer."""

from __future__ import annotations

import math

import pytest

from json_extractor_ext.schema_inferencer import (
    DRAFT_2020_12_SCHEMA,
    ISO_DATE_OR_DATETIME_PATTERN,
    ISO_DATE_PATTERN,
    ISO_DATETIME_PATTERN,
    _infer_string_constraints,
    _is_iso_date,
    _is_iso_datetime,
    _json_type_of,
    _normalize_types,
    infer_json_schema_from_csv,
    infer_json_schema_from_markdown_table,
    infer_json_schema_from_samples,
    parse_csv_records,
    parse_markdown_table_records,
)


def test_infer_empty_samples() -> None:
    schema = infer_json_schema_from_samples([], title="EmptyRecord")
    assert schema == {
        "$schema": DRAFT_2020_12_SCHEMA,
        "title": "EmptyRecord",
        "type": "object",
        "properties": {},
        "required": [],
    }


def test_infer_single_sample_primitive_types() -> None:
    sample = {
        "active": True,
        "count": 3,
        "score": 4.5,
        "label": "alpha",
        "empty": None,
    }
    schema = infer_json_schema_from_samples([sample])
    assert schema["$schema"] == DRAFT_2020_12_SCHEMA
    assert schema["title"] == "InferredRecord"
    assert schema["type"] == "object"
    assert schema["required"] == ["active", "count", "score", "label", "empty"]
    assert schema["properties"] == {
        "active": {"type": "boolean"},
        "count": {"type": "integer"},
        "score": {"type": "number"},
        "label": {"type": "string"},
        "empty": {"type": "null"},
    }


def test_infer_multiple_samples_required_and_optional_fields() -> None:
    records = [
        {"id": 1, "name": "Alice", "nickname": "Ali"},
        {"id": 2, "name": "Bob"},
        {"id": 3, "name": "Charlie", "role": "admin"},
    ]
    schema = infer_json_schema_from_samples(records, title="User")
    assert schema["title"] == "User"
    assert schema["required"] == ["id", "name"]
    assert set(schema["properties"]) == {"id", "name", "nickname", "role"}
    assert schema["properties"]["id"] == {"type": "integer"}
    assert schema["properties"]["nickname"] == {"type": "string"}
    assert schema["properties"]["role"] == {"type": "string"}


def test_infer_mixed_types_and_integer_number_widening() -> None:
    records = [
        {"amount": 10, "mixed": True},
        {"amount": 12.5, "mixed": 42},
        {"amount": 7, "mixed": "text"},
        {"amount": 0.25, "mixed": None},
    ]
    schema = infer_json_schema_from_samples(records)
    assert schema["properties"]["amount"] == {"type": "number"}
    assert schema["properties"]["mixed"] == {
        "type": ["boolean", "integer", "string", "null"]
    }


def test_infer_nullable_field_and_nullable_enum() -> None:
    records = [
        {"status": "open", "note": "first"},
        {"status": "closed", "note": None},
        {"status": None, "note": "second"},
        {"status": "open", "note": "third"},
    ]
    schema = infer_json_schema_from_samples(records)
    assert schema["properties"]["status"] == {
        "type": ["string", "null"],
        "enum": ["closed", "open", None],
    }
    assert schema["properties"]["note"] == {
        "type": ["string", "null"],
    }


def test_infer_iso_date_datetime_and_mixed_formats() -> None:
    records = [
        {
            "created_date": "2025-01-15",
            "updated_at": "2025-01-15T08:30:00Z",
            "event_time": "2025-01-15",
        },
        {
            "created_date": "2025-02-20",
            "updated_at": "2025-02-20 14:45:30.123+03:00",
            "event_time": "2025-02-20T09:00:00",
        },
    ]
    schema = infer_json_schema_from_samples(records)
    assert schema["properties"]["created_date"] == {
        "type": "string",
        "format": "date",
        "pattern": ISO_DATE_PATTERN,
    }
    assert schema["properties"]["updated_at"] == {
        "type": "string",
        "format": "date-time",
        "pattern": ISO_DATETIME_PATTERN,
    }
    assert schema["properties"]["event_time"] == {
        "type": "string",
        "pattern": ISO_DATE_OR_DATETIME_PATTERN,
    }


def test_infer_nested_objects_and_arrays() -> None:
    records = [
        {
            "meta": {"source": "api", "version": 1},
            "tags": ["a", "b"],
            "items": [{"sku": "X1", "qty": 2}],
            "empty_list": [],
        },
        {
            "meta": {"source": "cli", "extra": True},
            "tags": ["a"],
            "items": [{"sku": "Y2", "qty": 1.5, "discount": 0.1}],
            "empty_list": [],
        },
    ]
    schema = infer_json_schema_from_samples(records)

    meta_schema = schema["properties"]["meta"]
    assert meta_schema["type"] == "object"
    assert meta_schema["required"] == ["source"]
    assert meta_schema["properties"]["version"] == {"type": "integer"}
    assert meta_schema["properties"]["extra"] == {"type": "boolean"}

    tags_schema = schema["properties"]["tags"]
    assert tags_schema == {
        "type": "array",
        "items": {"type": "string", "enum": ["a", "b"]},
    }

    items_schema = schema["properties"]["items"]
    assert items_schema["type"] == "array"
    assert items_schema["items"]["type"] == "object"
    assert items_schema["items"]["required"] == ["sku", "qty"]
    assert items_schema["items"]["properties"]["qty"] == {"type": "number"}
    assert items_schema["items"]["properties"]["discount"] == {"type": "number"}

    assert schema["properties"]["empty_list"] == {"type": "array"}


def test_infer_determinism() -> None:
    records = [
        {"b": 1, "a": "x", "nested": {"k": True, "m": 2.0}},
        {"b": 2.5, "a": "y", "nested": {"k": False}},
        {"b": 3, "a": "x", "nested": {"k": True, "m": 1}},
    ]
    first = infer_json_schema_from_samples(records, title="Det")
    second = infer_json_schema_from_samples(records, title="Det")
    assert first == second
    assert list(first.keys()) == list(second.keys())


@pytest.mark.parametrize(
    ("records", "title", "exc_type"),
    [
        ({"a": 1}, "T", TypeError),
        ("not-a-list", "T", TypeError),
        (b"bytes", "T", TypeError),
        (123, "T", TypeError),
        ([], 99, TypeError),
        (["not-a-dict"], "T", TypeError),
        ([{1: "bad-key"}], "T", TypeError),
        ([{"val": float("nan")}], "T", ValueError),
        ([{"val": float("inf")}], "T", ValueError),
        ([{"val": {1, 2}}], "T", TypeError),
    ],
)
def test_infer_validation_errors(records: object, title: object, exc_type: type[Exception]) -> None:
    with pytest.raises(exc_type):
        infer_json_schema_from_samples(records, title=title)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2025-02-28", True),
        ("2024-02-29", True),
        ("2025-02-29", False),
        ("2025-13-01", False),
        ("2025-02-28T00:00:00", False),
        ("25-02-28", False),
    ],
)
def test_is_iso_date(value: str, expected: bool) -> None:
    assert _is_iso_date(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2025-05-01T12:30:45", True),
        ("2025-05-01 12:30:45.123456Z", True),
        ("2025-05-01T12:30:45+03:00", True),
        ("2025-05-01T25:00:00", False),
        ("2025-05-01", False),
    ],
)
def test_is_iso_datetime(value: str, expected: bool) -> None:
    assert _is_iso_datetime(value) is expected


def test_json_type_of_primitives_containers_and_errors() -> None:
    assert _json_type_of(None) == "null"
    assert _json_type_of(False) == "boolean"
    assert _json_type_of(0) == "integer"
    assert _json_type_of(1.5) == "number"
    assert _json_type_of("abc") == "string"
    assert _json_type_of([1, 2]) == "array"
    assert _json_type_of({"k": "v"}) == "object"

    with pytest.raises(ValueError):
        _json_type_of(math.nan)
    with pytest.raises(ValueError):
        _json_type_of(-math.inf)
    with pytest.raises(TypeError):
        _json_type_of((1, 2))


def test_normalize_types_ordering_and_widening() -> None:
    assert _normalize_types({"string"}) == "string"
    assert _normalize_types({"integer", "number"}) == "number"
    assert _normalize_types({"integer", "number", "null"}) == ["number", "null"]
    assert _normalize_types({"null", "object", "string", "boolean"}) == [
        "boolean",
        "string",
        "object",
        "null",
    ]


def test_infer_string_constraints_enum_thresholds_and_exclusions() -> None:
    assert (
        _infer_string_constraints(
            [],
            is_nullable=False,
            max_enum_values=10,
            max_enum_ratio=0.75,
            min_enum_samples=2,
        )
        == {}
    )

    # Below min_enum_samples -> no enum
    assert (
        _infer_string_constraints(
            ["only_one"],
            is_nullable=False,
            max_enum_values=10,
            max_enum_ratio=0.75,
            min_enum_samples=2,
        )
        == {}
    )

    # Exceeds max_enum_ratio (2/2 = 1.0 > 0.75, also unique_count == sample_count) -> no enum
    assert (
        _infer_string_constraints(
            ["a", "b"],
            is_nullable=False,
            max_enum_values=10,
            max_enum_ratio=0.75,
            min_enum_samples=2,
        )
        == {}
    )

    # Long string (>64 chars) or newline -> excluded from enum
    long_str = "x" * 65
    assert (
        _infer_string_constraints(
            [long_str, long_str],
            is_nullable=False,
            max_enum_values=10,
            max_enum_ratio=0.75,
            min_enum_samples=2,
        )
        == {}
    )
    assert (
        _infer_string_constraints(
            ["line1\nline2", "line1\nline2"],
            is_nullable=False,
            max_enum_values=10,
            max_enum_ratio=0.75,
            min_enum_samples=2,
        )
        == {}
    )

    # Valid enum candidate with nullable=True
    assert _infer_string_constraints(
        ["b", "a", "b"],
        is_nullable=True,
        max_enum_values=5,
        max_enum_ratio=0.75,
        min_enum_samples=2,
    ) == {"enum": ["a", "b", None]}


def test_infer_json_schema_from_csv_coerced_and_uncoerced() -> None:
    csv_text = "id;active;score;note\n1;true;9.5;ok\n2;false;10;NA\n"
    coerced = infer_json_schema_from_csv(csv_text, title="CsvRow", delimiter=";")
    assert coerced["title"] == "CsvRow"
    assert coerced["required"] == ["id", "active", "score", "note"]
    assert coerced["properties"]["id"] == {"type": "integer"}
    assert coerced["properties"]["active"] == {"type": "boolean"}
    assert coerced["properties"]["score"] == {"type": "number"}
    assert coerced["properties"]["note"] == {"type": ["string", "null"]}

    raw = infer_json_schema_from_csv(csv_text, delimiter=";", coerce_types=False)
    assert raw["properties"]["id"] == {"type": "string"}
    assert raw["properties"]["active"] == {"type": "string"}


def test_parse_csv_records_empty_and_type_error() -> None:
    assert parse_csv_records("   \n  ") == []
    with pytest.raises(TypeError):
        parse_csv_records(None)  # type: ignore[arg-type]


def test_infer_json_schema_from_markdown_table_and_escaped_pipes() -> None:
    md = (
        "Intro text\n\n"
        "| name | count | tag |\n"
        "| :--- | :---: | ---: |\n"
        "| a\\|b | 1 | prod |\n"
        "| c | 2 | null |\n"
        "\nTrailing paragraph\n"
    )
    schema = infer_json_schema_from_markdown_table(md, title="MdRow")
    assert schema["title"] == "MdRow"
    assert schema["required"] == ["name", "count", "tag"]
    assert schema["properties"]["name"] == {"type": "string"}
    assert schema["properties"]["count"] == {"type": "integer"}
    assert schema["properties"]["tag"] == {"type": ["string", "null"]}

    records = parse_markdown_table_records(md)
    assert records == [
        {"name": "a|b", "count": 1, "tag": "prod"},
        {"name": "c", "count": 2, "tag": None},
    ]


def test_parse_markdown_table_records_no_table_and_type_error() -> None:
    assert parse_markdown_table_records("| only | pipes |\nnot a separator\n") == []
    with pytest.raises(TypeError):
        parse_markdown_table_records(123)  # type: ignore[arg-type]
