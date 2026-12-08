import dataclasses
import json
import socket
import sys
import types
from typing import Any, Literal, NotRequired, get_type_hints
from unittest.mock import Mock

import pytest

from json_extractor_ext.dataclass_codegen import schema_to_python_code
from json_extractor_ext.json_repair import repair_llm_json
from json_extractor_ext.schema_validator_ext import validate_draft2020


@pytest.mark.parametrize("value", [{"message": "None // True"}, [1, False], "a [string]", None])
def test_repair_leaves_valid_json_untouched(value):
    assert repair_llm_json(json.dumps(value)) == (value, [])


def test_repair_extracts_fenced_json_and_normalizes_tokens():
    raw = "Result follows:\n```JSON\n{'flags': [True, False, None,], // comment\n}\n```\nDone."

    value, repairs = repair_llm_json(raw)

    assert value == {"flags": [True, False, None]}
    assert sorted(repairs) == sorted([
        "stripped_markdown_fences",
        "converted_single_quotes",
        "normalized_python_literals",
        "removed_comments",
        "removed_trailing_commas",
    ])


def test_repair_trims_prose_without_changing_string_contents():
    raw = r'''Payload: {'text': 'It\'s "True",] // None', "url": "https://example.invalid/a"} Done.'''

    value, repairs = repair_llm_json(raw)

    assert value == {"text": "It's \"True\",] // None", "url": "https://example.invalid/a"}
    assert set(repairs) == {
        "trimmed_leading_text", "converted_single_quotes", "trimmed_trailing_text"
    }


def test_repair_closes_a_truncated_string_and_nested_containers():
    assert repair_llm_json('{"items": [{"label": "partial') == (
        {"items": [{"label": "partial"}]},
        ["closed_unterminated_string", "closed_unclosed_brackets"],
    )


@pytest.mark.parametrize("raw", ["", '{"value": Trueish}', '{"value": len([1])}'])
def test_repair_rejects_unrepairable_input_and_python_expressions(raw):
    with pytest.raises(json.JSONDecodeError):
        repair_llm_json(raw)


def test_repair_requires_text():
    with pytest.raises(TypeError, match="raw must be a str"):
        repair_llm_json(b"{}")


def test_validation_applies_local_pointer_and_ref_siblings():
    schema = {
        "$defs": {"a/b~c": {"type": "string", "$anchor": "text"}},
        "properties": {
            "name": {"$ref": "#/$defs/a~1b~0c", "minLength": 2},
            "alias": {"$ref": "#text"},
        },
    }

    assert validate_draft2020({"name": "ok", "alias": "yes"}, schema) == []
    errors = validate_draft2020({"name": "x", "alias": 3}, schema)

    assert [(error["path"], error["keyword"]) for error in errors] == [
        ("$.name", "minLength"), ("$.alias", "type")
    ]
    assert all(error["message"] for error in errors)


def test_validation_reports_tuple_and_additional_item_paths():
    schema = {"prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False}

    assert validate_draft2020(["name", 1], schema) == []
    errors = validate_draft2020(["name", True, "extra"], schema, path="$.row")

    assert [(error["path"], error["keyword"]) for error in errors] == [
        ("$.row[1]", "type"), ("$.row[2]", "items")
    ]


def test_validation_distinguishes_booleans_from_numbers_in_nested_values():
    schema = {"uniqueItems": True}

    assert validate_draft2020([{"value": True}, {"value": 1}], schema) == []
    assert [error["keyword"] for error in validate_draft2020(
        [{"value": 1}, {"value": 1.0}], schema
    )] == ["uniqueItems"]


def test_validation_applies_one_of_and_conditional_branches():
    schema = {
        "oneOf": [{"type": "integer"}, {"type": "number"}],
        "if": {"minimum": 0},
        "then": {"maximum": 10},
        "else": {"minimum": -10},
    }

    assert validate_draft2020(2.5, schema) == []
    assert [error["keyword"] for error in validate_draft2020(2, schema)] == ["oneOf"]
    assert [error["keyword"] for error in validate_draft2020(10.5, schema)] == ["maximum"]
    assert [error["keyword"] for error in validate_draft2020(-10.5, schema)] == ["minimum"]


def test_validation_rejects_cyclic_refs_at_the_same_instance_path():
    errors = validate_draft2020({}, {"$ref": "#"})

    assert len(errors) == 1
    assert errors[0]["path"] == "$"
    assert errors[0]["keyword"] == "$ref"
    assert "Cyclic" in errors[0]["message"]


def test_validation_does_not_fetch_remote_refs(monkeypatch):
    socket_factory = Mock(side_effect=AssertionError("network access during validation"))
    monkeypatch.setattr(socket, "socket", socket_factory)

    errors = validate_draft2020({}, {"$ref": "https://example.invalid/schema.json"})

    socket_factory.assert_not_called()
    assert len(errors) == 1
    assert errors[0]["keyword"] == "$ref"
    assert "Unresolvable" in errors[0]["message"]


@pytest.fixture
def generated_module(monkeypatch):
    module = types.ModuleType("_test_json_extractor_generated")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_codegen_dataclass_resolves_nested_refs_and_optional_fields(generated_module):
    schema = {
        "title": "order record",
        "type": "object",
        "$defs": {"line": {"title": "line item", "type": "object", "properties": {
            "count": {"type": "integer"},
        }, "required": ["count"]}},
        "properties": {
            "note": {"type": "string"},
            "lines": {"type": "array", "items": {"$ref": "#/$defs/line"}},
        },
        "required": ["lines"],
    }
    exec(schema_to_python_code(schema), vars(generated_module))
    order_type = generated_module.OrderRecord
    line_type = generated_module.LineItem

    assert get_type_hints(order_type) == {"lines": list[line_type], "note": str | None}
    assert dataclasses.asdict(order_type([line_type(count=2)])) == {
        "lines": [{"count": 2}], "note": None
    }
    with pytest.raises(TypeError):
        order_type()


def test_codegen_typeddict_preserves_keys_and_requiredness(generated_module):
    schema = {
        "title": "event",
        "properties": {
            "event-id": {"type": "integer"},
            "class": {"enum": ["start", "stop"]},
            "payload": {"$ref": "https://example.invalid/schema"},
        },
        "required": ["event-id"],
    }
    exec(schema_to_python_code(schema, style="typeddict"), vars(generated_module))
    event = generated_module.Event

    assert event.__required_keys__ == {"event-id"}
    assert event.__optional_keys__ == {"class", "payload"}
    assert get_type_hints(event, include_extras=True) == {
        "event-id": int,
        "class": NotRequired[Literal["start", "stop"]],
        "payload": NotRequired[Any],
    }


def test_codegen_keeps_schema_text_inert_and_avoids_field_collisions(generated_module):
    literal = "x']\ninjected = True\n#"
    schema = {
        "title": "7 ; injected = True",
        "properties": {
            "a_b": {"type": "integer"},
            "a-b": {"const": literal},
            "bad\nkey": {"type": "boolean"},
        },
    }
    exec(schema_to_python_code(schema), vars(generated_module))
    record = generated_module.Model7InjectedTrue
    fields = dataclasses.fields(record)

    assert "injected" not in vars(generated_module)
    assert {field.name: field.metadata.get("json_name", field.name) for field in fields} == {
        "a_b": "a_b", "a_b_2": "a-b", "bad_key": "bad\nkey"
    }
    assert get_type_hints(record)["a_b_2"] == Literal[literal] | None


def test_codegen_rejects_non_object_root_and_unknown_style():
    with pytest.raises(ValueError, match="root schema must describe an object"):
        schema_to_python_code({"type": "array"})
    with pytest.raises(ValueError, match="style must be"):
        schema_to_python_code({"type": "object"}, style="class")
