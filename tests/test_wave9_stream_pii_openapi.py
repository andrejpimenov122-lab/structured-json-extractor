import pytest

from json_extractor_ext.confidence_scorer import score_extraction_confidence
from json_extractor_ext.jsonl_stream_processor import process_jsonl_lines
from json_extractor_ext.pii_redactor import redact_pii, restore_pii


# ---------------------------------------------------------------------------
# jsonl_stream_processor tests
# ---------------------------------------------------------------------------


def test_process_jsonl_lines_valid_repaired_and_blank():
    lines = [
        "",
        "   \t  ",
        '{"name": "Ada", "score": 10}',
        "{'name': 'Grace', 'score': 20,}",
    ]
    seen_records = []

    def extract(record):
        seen_records.append(record)
        return record["name"].upper()

    out = process_jsonl_lines(lines, extract)

    assert out["results"] == ["ADA", "GRACE"]
    assert out["dead_letters"] == []
    assert seen_records == [
        {"name": "Ada", "score": 10},
        {"name": "Grace", "score": 20},
    ]
    stats = out["stats"]
    assert stats["total_lines"] == 4
    assert stats["blank_lines"] == 2
    assert stats["duplicates"] == 0
    assert stats["processed"] == 2
    assert stats["repaired"] == 1
    assert stats["failed"] == 0
    assert stats["elapsed_seconds"] >= 0.0
    assert stats["lines_per_second"] >= 0.0


def test_process_jsonl_lines_deduplication_canonical():
    lines = [
        '{"b": 2, "a": 1}',
        '  { "a" : 1 , "b" : 2 }  ',
        "{'a': 1, 'b': 2,}",
        '{"a": 1, "b": 3}',
    ]
    calls = 0

    def extract(record):
        nonlocal calls
        calls += 1
        return record["a"] + record["b"]

    out = process_jsonl_lines(lines, extract)

    assert out["results"] == [3, 4]
    assert calls == 2
    assert out["stats"]["duplicates"] == 2
    assert out["stats"]["processed"] == 2
    assert out["stats"]["repaired"] == 0


def test_process_jsonl_lines_dead_letters_and_dedup_on_failures():
    lines = [
        123,  # invalid input type
        "{not valid json at all",  # parse error
        "{not valid json at all",  # duplicate parse error
        '{"ok": false}',  # extract error
        '{"ok": false}',  # duplicate of failed extract (not retried)
    ]

    def extract(record):
        if not record.get("ok"):
            raise ValueError("rejected record")
        return record

    out = process_jsonl_lines(lines, extract)

    assert out["results"] == []
    assert out["stats"]["failed"] == 3
    assert out["stats"]["duplicates"] == 2
    assert out["stats"]["processed"] == 0

    dl = out["dead_letters"]
    assert len(dl) == 3

    assert dl[0]["line_number"] == 1
    assert dl[0]["raw_line"] == 123
    assert dl[0]["content_hash"] is None
    assert dl[0]["stage"] == "input"
    assert dl[0]["error_type"] == "TypeError"

    assert dl[1]["line_number"] == 2
    assert dl[1]["stage"] == "parse"
    assert isinstance(dl[1]["content_hash"], str) and len(dl[1]["content_hash"]) == 64

    assert dl[2]["line_number"] == 4
    assert dl[2]["stage"] == "extract"
    assert dl[2]["error_type"] == "ValueError"
    assert dl[2]["error"] == "rejected record"


def test_process_jsonl_lines_noncallable_and_single_pass_generator():
    consumed = False

    def gen():
        nonlocal consumed
        consumed = True
        yield '{"x": 1}'

    with pytest.raises(TypeError, match="callable"):
        process_jsonl_lines(gen(), "not_callable")  # type: ignore[arg-type]

    assert consumed is False

    out = process_jsonl_lines(gen(), lambda r: r["x"] * 2)
    assert consumed is True
    assert out["results"] == [2]


def test_process_jsonl_lines_propagates_iterator_errors():
    def failing_gen():
        yield '{"a": 1}'
        raise RuntimeError("stream broken")

    with pytest.raises(RuntimeError, match="stream broken"):
        process_jsonl_lines(failing_gen(), lambda r: r)


# ---------------------------------------------------------------------------
# pii_redactor tests
# ---------------------------------------------------------------------------


def test_redact_pii_all_categories_and_roundtrip():
    text = (
        "Contact alice@example.com or +1 415-555-0199 from 192.168.1.42 "
        "with IBAN DE89 3704 0044 0532 0130 00 and auth Bearer tok_123456.abc."
    )
    redacted, mapping = redact_pii(text)

    assert "[EMAIL_1]" in redacted
    assert "[PHONE_1]" in redacted
    assert "[IPV4_1]" in redacted
    assert "[IBAN_1]" in redacted
    assert "[BEARER_1]" in redacted

    assert mapping["[EMAIL_1]"] == "alice@example.com"
    assert mapping["[PHONE_1]"] == "+1 415-555-0199"
    assert mapping["[IPV4_1]"] == "192.168.1.42"
    assert mapping["[IBAN_1]"] == "DE89 3704 0044 0532 0130 00"
    assert mapping["[BEARER_1]"] == "Bearer tok_123456.abc"

    assert restore_pii(redacted, mapping) == text


def test_redact_pii_repeated_values_reuse_placeholder():
    text = "Primary: a@b.co, secondary: c@d.co, repeat: a@b.co, ip: 10.0.0.1 and 10.0.0.1"
    redacted, mapping = redact_pii(text)

    assert redacted == (
        "Primary: [EMAIL_1], secondary: [EMAIL_2], repeat: [EMAIL_1], "
        "ip: [IPV4_1] and [IPV4_1]"
    )
    assert mapping == {
        "[EMAIL_1]": "a@b.co",
        "[EMAIL_2]": "c@d.co",
        "[IPV4_1]": "10.0.0.1",
    }
    assert restore_pii(redacted, mapping) == text


def test_redact_pii_empty_and_date_not_treated_as_phone():
    assert redact_pii("") == ("", {})
    assert restore_pii("", {}) == ""

    plain = "Scheduled for 2026-11-22 with no sensitive info."
    redacted, mapping = redact_pii(plain)
    assert redacted == plain
    assert mapping == {}


def test_restore_pii_shared_prefix_and_placeholder_like_values():
    emails = [f"user{i}@example.com" for i in range(1, 12)]
    text = " ".join(emails)
    redacted, mapping = redact_pii(text)

    assert "[EMAIL_1]" in redacted
    assert "[EMAIL_10]" in redacted
    assert "[EMAIL_11]" in redacted
    assert restore_pii(redacted, mapping) == text

    # Single-pass restoration must not re-expand a placeholder inside a restored value.
    tricky_mapping = {"[EMAIL_1]": "literal_[EMAIL_2]", "[EMAIL_2]": "other@example.com"}
    assert restore_pii("[EMAIL_1] -> [EMAIL_2]", tricky_mapping) == (
        "literal_[EMAIL_2] -> other@example.com"
    )


def test_redact_pii_bearer_priority_over_embedded_patterns():
    text = "Authorization: Bearer 192.168.0.1.secret"
    redacted, mapping = redact_pii(text)

    assert redacted == "Authorization: [BEARER_1]"
    assert mapping == {"[BEARER_1]": "Bearer 192.168.0.1.secret"}


# ---------------------------------------------------------------------------
# confidence_scorer tests
# ---------------------------------------------------------------------------


def test_score_extraction_confidence_all_anchored_and_valid():
    source = "Name: Alice   Smith. Count: 42. Active: true. Tags: [] Meta: { }"
    extracted = {
        "name": "alice smith",
        "count": 42,
        "active": True,
        "tags": [],
        "meta": {},
    }
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer"},
            "active": {"type": "boolean"},
            "tags": {"type": "array"},
            "meta": {"type": "object"},
        },
        "required": ["name", "count", "active"],
    }

    report = score_extraction_confidence(extracted, source, schema)

    assert report["validation_errors"] == []
    assert report["overall_confidence"] == pytest.approx(1.0)
    assert set(report["field_scores"]) == {"/name", "/count", "/active", "/tags", "/meta"}
    assert all(entry["anchored"] is True for entry in report["field_scores"].values())

    name_anchor = report["field_scores"]["/name"]["anchor"]
    assert name_anchor["raw"] == "Alice   Smith"
    assert source[name_anchor["start"]:name_anchor["end"]] == "Alice   Smith"


def test_score_extraction_confidence_unanchored_and_schema_errors():
    source = "User is Bob."
    extracted = {"name": "Bob", "age": "thirty"}
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "age": {"type": "integer"},
        },
        "required": ["name", "age"],
    }

    report = score_extraction_confidence(extracted, source, schema)

    # 2 leaf fields (/name anchored, /age unanchored) + 1 schema error => 1 / 3
    assert len(report["validation_errors"]) == 1
    assert report["field_scores"]["/name"]["anchored"] is True
    assert report["field_scores"]["/age"] == {"anchored": False, "anchor": None}
    assert report["overall_confidence"] == pytest.approx(1 / 3)


def test_score_extraction_confidence_repairs_penalty():
    source = "Status: ok"
    extracted = {"status": "ok"}
    schema = {"type": "object", "properties": {"status": {"type": "string"}}}

    report = score_extraction_confidence(
        extracted, source, schema, repairs_applied=["r1", "r2"]
    )

    assert report["overall_confidence"] == pytest.approx(0.95 ** 2)


def test_score_extraction_confidence_number_boundaries_and_empty_dict():
    source = "Values: 12.34, -12, and 123."
    extracted = {"n": 12}
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}

    report = score_extraction_confidence(extracted, source, schema)
    assert report["field_scores"]["/n"] == {"anchored": False, "anchor": None}
    assert report["overall_confidence"] == 0.0

    empty_report = score_extraction_confidence({}, source, {"type": "object"})
    assert empty_report == {
        "overall_confidence": 0.0,
        "field_scores": {},
        "validation_errors": [],
    }


def test_score_extraction_confidence_pointer_escaping_and_type_checks():
    source = "Found alpha"
    extracted = {"a/b~c": ["alpha"]}
    schema = {"type": "object"}

    report = score_extraction_confidence(extracted, source, schema)
    assert "/a~1b~0c/0" in report["field_scores"]
    assert report["field_scores"]["/a~1b~0c/0"]["anchored"] is True

    with pytest.raises(TypeError, match="extracted"):
        score_extraction_confidence([], source, schema)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="source_text"):
        score_extraction_confidence(extracted, 123, schema)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="schema"):
        score_extraction_confidence(extracted, source, [])  # type: ignore[arg-type]
