"""Unit tests for json_extractor_ext.openapi_converter."""

from __future__ import annotations

import copy

import pytest

from json_extractor_ext.openapi_converter import (
    DRAFT_2020_12_SCHEMA_URI,
    json_schema_to_openapi_component,
    json_schema_to_openai_tool,
    openapi_component_to_json_schema,
    openai_tool_to_json_schema,
)


# ---------------------------------------------------------------------------
# Round-trip conversions
# ---------------------------------------------------------------------------


def test_round_trip_json_schema_via_openai_tool_realistic_schema() -> None:
    schema = {
        "$schema": DRAFT_2020_12_SCHEMA_URI,
        "title": "InvoiceExtraction",
        "description": "Extract structured invoice metadata and line items.",
        "type": "object",
        "properties": {
            "invoice_id": {"type": "string", "pattern": r"^INV-[0-9]{4,}$"},
            "currency": {"type": "string", "enum": ["USD", "EUR", "GBP"]},
            "total_amount": {"type": "number", "minimum": 0},
            "notes": {"type": ["string", "null"]},
            "line_items": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "sku": {"type": "string"},
                        "quantity": {"type": "integer", "minimum": 1},
                        "unit_price": {"type": "number", "exclusiveMinimum": 0},
                    },
                    "required": ["sku", "quantity", "unit_price"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["invoice_id", "currency", "total_amount", "line_items"],
        "additionalProperties": False,
    }
    original_snapshot = copy.deepcopy(schema)

    tool = json_schema_to_openai_tool(
        name="extract_invoice",
        description="Fallback tool description",
        schema=schema,
    )
    assert schema == original_snapshot
    assert tool["type"] == "function"
    assert tool["function"]["name"] == "extract_invoice"
    assert tool["function"]["description"] == "Fallback tool description"
    assert "strict" not in tool["function"]
    assert "$schema" not in tool["function"]["parameters"]

    restored = openai_tool_to_json_schema(tool)
    assert restored == schema


def test_openai_tool_to_json_schema_falls_back_to_function_metadata() -> None:
    tool = {
        "type": "function",
        "function": {
            "name": "lookup_customer",
            "description": "Find customer record by email.",
            "parameters": {
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            },
        },
    }

    restored = openai_tool_to_json_schema(tool)
    assert restored == {
        "$schema": DRAFT_2020_12_SCHEMA_URI,
        "title": "lookup_customer",
        "description": "Find customer record by email.",
        "type": "object",
        "properties": {"email": {"type": "string"}},
        "required": ["email"],
    }


def test_round_trip_openapi_component_with_defs_recursion_and_discriminator() -> None:
    schema = {
        "$schema": DRAFT_2020_12_SCHEMA_URI,
        "type": "object",
        "properties": {
            "event": {
                "oneOf": [
                    {"$ref": "#/$defs/CardPayment"},
                    {"$ref": "#/$defs/BankTransfer"},
                ],
                "discriminator": {
                    "propertyName": "kind",
                    "mapping": {
                        "card": "#/$defs/CardPayment",
                        "bank": "#/$defs/BankTransfer",
                    },
                },
            },
            "parent": {"$ref": "#"},
        },
        "required": ["event"],
        "$defs": {
            "CardPayment": {
                "type": "object",
                "properties": {
                    "kind": {"const": "card"},
                    "last4": {"type": "string", "minLength": 4, "maxLength": 4},
                },
                "required": ["kind", "last4"],
            },
            "BankTransfer": {
                "type": "object",
                "properties": {
                    "kind": {"const": "bank"},
                    "iban": {"type": "string"},
                },
                "required": ["kind", "iban"],
            },
        },
    }

    components = json_schema_to_openapi_component("PaymentEnvelope", schema)
    assert set(components) == {"PaymentEnvelope", "CardPayment", "BankTransfer"}
    assert components["PaymentEnvelope"]["properties"]["parent"] == {
        "$ref": "#/components/schemas/PaymentEnvelope"
    }
    assert components["PaymentEnvelope"]["properties"]["event"]["discriminator"] == {
        "propertyName": "kind",
        "mapping": {
            "card": "#/components/schemas/CardPayment",
            "bank": "#/components/schemas/BankTransfer",
        },
    }

    # Verify all three input wrapper shapes accepted by openapi_component_to_json_schema.
    restored_direct = openapi_component_to_json_schema(components, name="PaymentEnvelope")
    restored_schemas_wrap = openapi_component_to_json_schema({"schemas": components})
    restored_oas_wrap = openapi_component_to_json_schema(
        {"components": {"schemas": components}}, name="PaymentEnvelope"
    )
    assert restored_direct == schema
    assert restored_schemas_wrap == schema
    assert restored_oas_wrap == schema


# ---------------------------------------------------------------------------
# Nullable handling (_make_nullable & OpenAPI 3.0 nullable flag)
# ---------------------------------------------------------------------------


def test_nullable_handling_across_types_enum_const_anyof_and_untyped() -> None:
    schema = {
        "type": "object",
        "properties": {
            "scalar": {"type": "string", "nullable": True},
            "already_null": {"type": "null", "nullable": True},
            "union_type": {"type": ["string", "integer"], "nullable": True},
            "union_with_null": {"type": ["string", "null"], "nullable": True},
            "with_enum": {"type": "string", "enum": ["A", "B"], "nullable": True},
            "enum_has_null": {"enum": ["A", None], "nullable": True},
            "with_const": {"type": "string", "const": "FIXED", "nullable": True},
            "with_anyof": {
                "anyOf": [{"type": "string"}, {"type": "integer"}],
                "nullable": True,
            },
            "anyof_has_null": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "nullable": True,
            },
            "untyped_meta": {"description": "opaque payload", "nullable": True},
            "empty_nullable": {"nullable": True},
            "explicit_false": {"type": "boolean", "nullable": False},
        },
    }

    components = json_schema_to_openapi_component("NullableDemo", schema)
    props = components["NullableDemo"]["properties"]

    assert props["scalar"] == {"type": ["string", "null"]}
    assert props["already_null"] == {"type": "null"}
    assert props["union_type"] == {"type": ["string", "integer", "null"]}
    assert props["union_with_null"] == {"type": ["string", "null"]}
    assert props["with_enum"] == {"type": ["string", "null"], "enum": ["A", "B", None]}
    assert props["enum_has_null"] == {"anyOf": [{"enum": ["A", None]}, {"type": "null"}]}
    assert props["with_const"] == {"type": ["string", "null"], "enum": ["FIXED", None]}
    assert props["with_anyof"] == {
        "anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]
    }
    assert props["anyof_has_null"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    assert props["untyped_meta"] == {
        "anyOf": [{"description": "opaque payload"}, {"type": "null"}]
    }
    assert props["empty_nullable"] == {}
    assert props["explicit_false"] == {"type": "boolean"}


# ---------------------------------------------------------------------------
# Strict mode flags (OpenAI Structured Outputs)
# ---------------------------------------------------------------------------


def test_openai_tool_strict_mode_true_transforms_optional_fields_and_defs() -> None:
    schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "nickname": {"type": "string"},
            "node": {"$ref": "#/$defs/Node"},
        },
        "required": ["id", "node"],
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "weight": {"type": "number"},
                    "next": {"$ref": "#/$defs/Node"},
                },
                "required": ["label"],
            }
        },
    }

    tool = json_schema_to_openai_tool("build_graph", "Build node graph", schema, strict=True)
    assert tool["function"]["strict"] is True

    params = tool["function"]["parameters"]
    assert params["additionalProperties"] is False
    assert params["required"] == ["id", "nickname", "node"]
    assert params["properties"]["id"] == {"type": "string"}
    assert params["properties"]["nickname"] == {"type": ["string", "null"]}

    # First expansion of Node is inlined; recursive reference emits strict $defs["Node"].
    inlined_node = params["properties"]["node"]
    assert inlined_node["additionalProperties"] is False
    assert inlined_node["required"] == ["label", "weight", "next"]
    assert inlined_node["properties"]["weight"] == {"type": ["number", "null"]}
    assert inlined_node["properties"]["next"] == {
        "anyOf": [{"$ref": "#/$defs/Node"}, {"type": "null"}]
    }

    def_node = params["$defs"]["Node"]
    assert def_node["additionalProperties"] is False
    assert def_node["required"] == ["label", "weight", "next"]


def test_openai_tool_strict_false_sets_flag_without_rewriting_schema() -> None:
    schema = {
        "type": "object",
        "properties": {
            "required_field": {"type": "string"},
            "optional_field": {"type": "integer"},
        },
        "required": ["required_field"],
    }

    tool = json_schema_to_openai_tool("search_items", "Search", schema, strict=False)
    assert tool["function"]["strict"] is False
    params = tool["function"]["parameters"]
    assert "additionalProperties" not in params
    assert params["required"] == ["required_field"]
    assert params["properties"]["optional_field"] == {"type": "integer"}


# ---------------------------------------------------------------------------
# Local $ref, JSON Pointer escaping, $anchor, $dynamicRef, and local $id
# ---------------------------------------------------------------------------


def test_local_refs_anchors_dynamic_refs_local_ids_and_escaped_pointers() -> None:
    schema = {
        "$schema": DRAFT_2020_12_SCHEMA_URI,
        "$id": "https://example.invalid/root.json",
        "type": "object",
        "properties": {
            "escaped": {"$ref": "#/$defs/a~1b~0c"},
            "by_anchor": {"$ref": "#zip_code"},
            "by_dynamic": {"$dynamicRef": "#dyn_tag"},
            "by_hash_id": {"$ref": "#legacy_anchor"},
            "by_local_id": {"$ref": "urn:local:money"},
            "from_array_ptr": {"$ref": "#/$defs/UnionHolder/anyOf/1"},
        },
        "$defs": {
            "a/b~c": {"type": "string", "minLength": 2},
            "Zip": {"$anchor": "zip_code", "type": "string", "pattern": r"^[0-9]{5}$"},
            "DynamicTag": {"$dynamicAnchor": "dyn_tag", "type": "string"},
            "LegacyId": {"$id": "#legacy_anchor", "type": "boolean"},
            "Money": {
                "$id": "urn:local:money",
                "type": "object",
                "properties": {"cents": {"type": "integer"}},
                "required": ["cents"],
            },
            "UnionHolder": {
                "anyOf": [{"type": "null"}, {"type": "integer", "minimum": 1}]
            },
        },
    }

    tool = json_schema_to_openai_tool("resolve_refs", "Test local refs", schema)
    props = tool["function"]["parameters"]["properties"]

    assert "$defs" not in tool["function"]["parameters"]
    assert props["escaped"] == {"type": "string", "minLength": 2}
    assert props["by_anchor"] == {"type": "string", "pattern": r"^[0-9]{5}$"}
    assert props["by_dynamic"] == {"type": "string"}
    assert props["by_hash_id"] == {"type": "boolean"}
    assert props["by_local_id"] == {
        "type": "object",
        "properties": {"cents": {"type": "integer"}},
        "required": ["cents"],
    }
    assert props["from_array_ptr"] == {"type": "integer", "minimum": 1}


def test_recursive_ref_with_siblings_uses_allof_when_constraints_present() -> None:
    schema = {
        "type": "object",
        "properties": {
            "annotated_self": {"$ref": "#", "description": "Parent link"},
            "constrained_self": {
                "$ref": "#",
                "description": "Non-empty parent",
                "minProperties": 1,
            },
        },
    }

    tool = json_schema_to_openai_tool("tree_op", "Recursive root refs", schema)
    props = tool["function"]["parameters"]["properties"]

    assert props["annotated_self"] == {"$ref": "#", "description": "Parent link"}
    assert props["constrained_self"] == {
        "allOf": [{"$ref": "#"}, {"minProperties": 1}],
        "description": "Non-empty parent",
    }


# ---------------------------------------------------------------------------
# Component name sanitisation, uniqueness, and root $ref unwrapping
# ---------------------------------------------------------------------------


def test_openapi_component_name_sanitisation_and_collision_uniqueness() -> None:
    schema = {
        "type": "object",
        "properties": {
            "first": {"$ref": "#/$defs/User Profile!"},
            "second": {"$ref": "#/$defs/User@Profile?"},
            "fallback_one": {"$ref": "#/$defs/___"},
            "fallback_two": {"$ref": "#/$defs/!!!"},
            "collides_with_root": {"$ref": "#/$defs/Order"},
        },
        "$defs": {
            "User Profile!": {"type": "string"},
            "User@Profile?": {"type": "integer"},
            "___": {"type": "boolean"},
            "!!!": {"type": "number"},
            "Order": {"type": "string", "maxLength": 10},
        },
    }

    components = json_schema_to_openapi_component("Order", schema)

    assert set(components) == {
        "Order",
        "User_Profile",
        "User_Profile_2",
        "Component",
        "Component_2",
        "Order_2",
    }
    root_props = components["Order"]["properties"]
    assert root_props["first"] == {"$ref": "#/components/schemas/User_Profile"}
    assert root_props["second"] == {"$ref": "#/components/schemas/User_Profile_2"}
    assert root_props["fallback_one"] == {"$ref": "#/components/schemas/Component"}
    assert root_props["fallback_two"] == {"$ref": "#/components/schemas/Component_2"}
    assert root_props["collides_with_root"] == {"$ref": "#/components/schemas/Order_2"}


def test_openapi_component_unwraps_root_ref_and_aliases_self_references() -> None:
    schema = {
        "$ref": "#/$defs/Node",
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "child": {"$ref": "#/$defs/Node", "description": "Next node"},
                },
                "required": ["value"],
            }
        },
    }

    components = json_schema_to_openapi_component("GraphNode", schema)
    assert list(components) == ["GraphNode"]
    assert components["GraphNode"] == {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "child": {
                "$ref": "#/components/schemas/GraphNode",
                "description": "Next node",
            },
        },
        "required": ["value"],
    }


# ---------------------------------------------------------------------------
# Type normalisation and union lists
# ---------------------------------------------------------------------------


def test_type_normalisation_deduplicates_and_collapses_singleton_lists() -> None:
    schema = {
        "type": ["object", "object"],
        "properties": {
            "single_in_list": {"type": ["string", "string"]},
            "deduped_union": {"type": ["integer", "null", "integer", "string", "null"]},
        },
        "required": ["single_in_list", "single_in_list"],
    }

    tool = json_schema_to_openai_tool("norm_types", "Normalize types", schema)
    params = tool["function"]["parameters"]

    assert params["type"] == "object"
    assert params["required"] == ["single_in_list"]
    assert params["properties"]["single_in_list"] == {"type": "string"}
    assert params["properties"]["deduped_union"] == {
        "type": ["integer", "null", "string"]
    }


def test_invalid_schema_types_raise_value_error() -> None:
    for bad_type in ("timestamp", [], ["string", "decimal"], ["string", 123], 42):
        schema = {"type": "object", "properties": {"field": {"type": bad_type}}}
        with pytest.raises(ValueError, match="type"):
            json_schema_to_openai_tool("bad_type_tool", "Desc", schema)
        with pytest.raises(ValueError, match="type"):
            json_schema_to_openapi_component("BadTypeComp", schema)


# ---------------------------------------------------------------------------
# Schema merging (_merge_schemas) and allOf fallback
# ---------------------------------------------------------------------------


def test_ref_sibling_merging_flattens_compatible_bounds_props_and_required() -> None:
    schema = {
        "type": "object",
        "properties": {
            "config": {
                "$ref": "#/$defs/BaseConfig",
                "title": "OverriddenTitle",
                "description": "Overridden description",
                "properties": {
                    "retries": {"minimum": 2, "maximum": 5},
                    "timeout": {"type": "number", "exclusiveMinimum": 0.5},
                },
                "required": ["retries", "timeout"],
            }
        },
        "$defs": {
            "BaseConfig": {
                "title": "BaseTitle",
                "type": "object",
                "properties": {
                    "retries": {"type": "integer", "minimum": 0, "maximum": 10},
                    "mode": {"type": "string"},
                },
                "required": ["mode", "retries"],
            }
        },
    }

    tool = json_schema_to_openai_tool("configure", "Merge test", schema)
    merged = tool["function"]["parameters"]["properties"]["config"]

    assert "allOf" not in merged
    assert merged == {
        "type": "object",
        "title": "OverriddenTitle",
        "description": "Overridden description",
        "properties": {
            "retries": {"type": "integer", "minimum": 2, "maximum": 5},
            "mode": {"type": "string"},
            "timeout": {"type": "number", "exclusiveMinimum": 0.5},
        },
        "required": ["mode", "retries", "timeout"],
    }


def test_ref_sibling_merging_falls_back_to_allof_on_conflicting_keywords() -> None:
    schema = {
        "type": "object",
        "properties": {
            "code": {
                "$ref": "#/$defs/AlphaPrefix",
                "pattern": r"[0-9]{3}$",
                "description": "Starts with alpha and ends with 3 digits",
            }
        },
        "$defs": {
            "AlphaPrefix": {
                "type": "string",
                "pattern": r"^[A-Z]+-",
            }
        },
    }

    tool = json_schema_to_openai_tool("validate_code", "Conflict merge", schema)
    code_prop = tool["function"]["parameters"]["properties"]["code"]

    assert code_prop == {
        "allOf": [
            {"type": "string", "pattern": r"^[A-Z]+-"},
            {"pattern": r"[0-9]{3}$"},
        ],
        "description": "Starts with alpha and ends with 3 digits",
    }


# ---------------------------------------------------------------------------
# Legacy keyword normalisations, const/enum, untyped arrays, boolean schemas
# ---------------------------------------------------------------------------


def test_legacy_bounds_tuples_const_untyped_arrays_and_boolean_subschemas() -> None:
    schema = {
        "type": "object",
        "properties": {
            "bounded": {
                "type": "number",
                "minimum": 0,
                "exclusiveMinimum": True,
                "maximum": 100,
                "exclusiveMaximum": False,
            },
            "legacy_tuple": {
                "type": "array",
                "items": [{"type": "string"}, {"type": "integer"}],
                "additionalItems": False,
            },
            "untyped_array": {"type": "array"},
            "const_only": {"type": "string", "const": "v2"},
            "const_in_enum": {"const": 1, "enum": [1, 2]},
            "const_not_in_enum": {"const": 3, "enum": [1, 2]},
            "any_val": True,
            "never_val": False,
        },
        "additionalProperties": False,
    }

    tool = json_schema_to_openai_tool("legacy_norm", "Normalize legacy", schema)
    props = tool["function"]["parameters"]["properties"]

    assert props["bounded"] == {"type": "number", "exclusiveMinimum": 0, "maximum": 100}
    assert props["legacy_tuple"] == {
        "type": "array",
        "prefixItems": [{"type": "string"}, {"type": "integer"}],
        "items": False,
    }
    assert props["untyped_array"] == {"type": "array", "items": {}}
    assert props["const_only"] == {"type": "string", "enum": ["v2"]}
    assert props["const_in_enum"] == {"enum": [1]}
    assert props["const_not_in_enum"] == {"enum": []}
    assert props["any_val"] == {}
    assert props["never_val"] == {"not": {}}
    assert tool["function"]["parameters"]["additionalProperties"] is False


# ---------------------------------------------------------------------------
# Error paths and input validation
# ---------------------------------------------------------------------------


def test_json_schema_to_openai_tool_argument_and_root_validation_errors() -> None:
    valid_schema = {"type": "object", "properties": {}}

    with pytest.raises(TypeError, match="name must be a str"):
        json_schema_to_openai_tool(123, "desc", valid_schema)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="name must be 1-64"):
        json_schema_to_openai_tool("", "desc", valid_schema)
    with pytest.raises(ValueError, match="name must be 1-64"):
        json_schema_to_openai_tool("invalid.tool.name", "desc", valid_schema)
    with pytest.raises(ValueError, match="name must be 1-64"):
        json_schema_to_openai_tool("a" * 65, "desc", valid_schema)
    with pytest.raises(TypeError, match="description must be a str"):
        json_schema_to_openai_tool("ok_name", None, valid_schema)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="schema must be a dict"):
        json_schema_to_openai_tool("ok_name", "desc", True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="strict must be a bool or None"):
        json_schema_to_openai_tool("ok_name", "desc", valid_schema, strict="yes")  # type: ignore[arg-type]

    # Non-object or unsatisfiable root schemas are rejected for OpenAI function tools.
    with pytest.raises(ValueError, match="root schema must describe an object"):
        json_schema_to_openai_tool("ok_name", "desc", {"type": "string"})
    with pytest.raises(ValueError, match="root schema must describe an object"):
        json_schema_to_openai_tool("ok_name", "desc", {"enum": ["a", "b"]})
    with pytest.raises(ValueError, match="satisfiable object"):
        json_schema_to_openai_tool("ok_name", "desc", {"not": {}})


@pytest.mark.parametrize(
    ("bad_ref_schema", "match_pattern"),
    [
        (
            {"type": "object", "properties": {"x": {"$ref": ""}}},
            r"\$ref must be a non-empty string",
        ),
        (
            {"type": "object", "properties": {"x": {"$ref": "https://example.com/s.json"}}},
            r"External or unresolvable \$ref",
        ),
        (
            {"type": "object", "properties": {"x": {"$ref": "#/$defs/DoesNotExist"}}},
            r"Unresolvable local \$ref",
        ),
        (
            {"type": "object", "properties": {"x": {"$ref": "#missing_anchor"}}},
            r"Unresolvable local \$anchor \$ref",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["ok"]},
                    "x": {"$ref": "#/properties/status/enum/0"},
                },
            },
            r"non-schema data keyword",
        ),
        (
            {
                "type": "object",
                "properties": {"x": {"$ref": "#/$defs/ListDef/anyOf/5"}},
                "$defs": {"ListDef": {"anyOf": [{"type": "string"}]}},
            },
            r"Out-of-range array index",
        ),
        (
            {
                "type": "object",
                "properties": {"x": {"$ref": "#/$defs/ListDef/anyOf/not_an_int"}},
                "$defs": {"ListDef": {"anyOf": [{"type": "string"}]}},
            },
            r"Unresolvable array index",
        ),
    ],
)
def test_invalid_and_unresolvable_refs_raise_value_error(
    bad_ref_schema: dict, match_pattern: str
) -> None:
    with pytest.raises(ValueError, match=match_pattern):
        json_schema_to_openai_tool("ref_err", "Desc", bad_ref_schema)


def test_unguarded_cyclic_ref_raises_value_error_in_both_converters() -> None:
    cyclic_defs = {
        "type": "object",
        "properties": {"item": {"$ref": "#/$defs/A"}},
        "$defs": {
            "A": {"$ref": "#/$defs/B"},
            "B": {"$ref": "#/$defs/A"},
        },
    }
    with pytest.raises(ValueError, match="Cyclic"):
        json_schema_to_openai_tool("cycle_tool", "Desc", cyclic_defs)
    with pytest.raises(ValueError, match="Cyclic"):
        json_schema_to_openapi_component("CycleComp", cyclic_defs)

    cyclic_root = {"$ref": "#"}
    with pytest.raises(ValueError, match="Cyclic"):
        json_schema_to_openapi_component("SelfCycle", cyclic_root)


def test_malformed_subschema_keywords_raise_expected_errors() -> None:
    with pytest.raises(TypeError, match="Schema node must be a dict or bool"):
        json_schema_to_openai_tool(
            "bad_node", "Desc", {"type": "object", "properties": {"a": 123}}
        )
    with pytest.raises(ValueError, match="'required' must be a list of strings"):
        json_schema_to_openai_tool(
            "bad_req", "Desc", {"type": "object", "required": [123]}
        )
    with pytest.raises(ValueError, match="'properties' must be a dict"):
        json_schema_to_openai_tool(
            "bad_props", "Desc", {"type": "object", "properties": []}
        )
    with pytest.raises(ValueError, match="'anyOf' must be a list"):
        json_schema_to_openai_tool(
            "bad_anyof",
            "Desc",
            {"type": "object", "properties": {"x": {"anyOf": {}}}},
        )
    with pytest.raises(ValueError, match="'enum' must be a list"):
        json_schema_to_openapi_component(
            "BadEnum", {"type": "object", "properties": {"x": {"enum": "not-a-list"}}}
        )


def test_json_schema_to_openapi_component_input_validation_errors() -> None:
    with pytest.raises(TypeError, match="name must be a str"):
        json_schema_to_openapi_component(42, {"type": "object"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="OpenAPI 3.1 component key"):
        json_schema_to_openapi_component("", {"type": "object"})
    with pytest.raises(ValueError, match="OpenAPI 3.1 component key"):
        json_schema_to_openapi_component("Bad Name!", {"type": "object"})
    with pytest.raises(TypeError, match="schema must be a dict"):
        json_schema_to_openapi_component("Valid.Name_1", [])  # type: ignore[arg-type]


def test_reverse_converters_reject_invalid_inputs_and_dangling_component_refs() -> None:
    # openai_tool_to_json_schema errors
    with pytest.raises(TypeError, match="tool must be a dict"):
        openai_tool_to_json_schema([])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="OpenAI function tool"):
        openai_tool_to_json_schema({"type": "other", "function": {}})
    with pytest.raises(ValueError, match="name"):
        openai_tool_to_json_schema({"type": "function", "function": {"name": ""}})
    with pytest.raises(ValueError, match="parameters"):
        openai_tool_to_json_schema(
            {"type": "function", "function": {"name": "fn", "parameters": None}}
        )

    # openapi_component_to_json_schema errors
    with pytest.raises(TypeError, match="component must be a dict"):
        openapi_component_to_json_schema("not-a-dict")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must not be empty"):
        openapi_component_to_json_schema({})
    with pytest.raises(ValueError, match="not found"):
        openapi_component_to_json_schema({"User": {"type": "object"}}, name="Missing")
    with pytest.raises(TypeError, match="must be a dict"):
        openapi_component_to_json_schema({"User": True})
    with pytest.raises(ValueError, match="Unresolvable OpenAPI component"):
        openapi_component_to_json_schema(
            {
                "Order": {
                    "type": "object",
                    "properties": {
                        "user": {"$ref": "#/components/schemas/MissingUser"}
                    },
                }
            }
        )
