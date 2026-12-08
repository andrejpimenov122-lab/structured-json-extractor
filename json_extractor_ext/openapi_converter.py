"""Bidirectional JSON Schema Draft 2020-12 <-> OpenAI Tool and OpenAPI 3.1 converter."""

from __future__ import annotations

import copy
import re
import urllib.parse
from typing import Any

__all__ = [
    "json_schema_to_openai_tool",
    "json_schema_to_openapi_component",
    "openai_tool_to_json_schema",
    "openapi_component_to_json_schema",
]

DRAFT_2020_12_SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"

_OPENAI_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OPENAPI_COMPONENT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_VALID_JSON_TYPES = frozenset(
    {"null", "boolean", "object", "array", "number", "integer", "string"}
)

_STRIPPED_META_KEYS = frozenset(
    {
        "$schema",
        "$id",
        "$vocabulary",
        "$comment",
        "$anchor",
        "$dynamicAnchor",
        "$defs",
        "definitions",
    }
)

_ANNOTATION_KEYS = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "example",
        "deprecated",
        "readOnly",
        "writeOnly",
    }
)

_LOWER_BOUND_KEYS = frozenset(
    {
        "minimum",
        "exclusiveMinimum",
        "minLength",
        "minItems",
        "minProperties",
        "minContains",
    }
)

_UPPER_BOUND_KEYS = frozenset(
    {
        "maximum",
        "exclusiveMaximum",
        "maxLength",
        "maxItems",
        "maxProperties",
        "maxContains",
    }
)

_SINGLE_SUBSCHEMA_KEYS = frozenset(
    {
        "not",
        "if",
        "then",
        "else",
        "contains",
        "propertyNames",
        "contentSchema",
    }
)

_LIST_SUBSCHEMA_KEYS = frozenset({"prefixItems", "allOf", "anyOf", "oneOf"})

_MAP_SUBSCHEMA_KEYS = frozenset(
    {"properties", "patternProperties", "dependentSchemas"}
)

_BOOL_PRESERVED_SUBSCHEMA_KEYS = frozenset(
    {"additionalProperties", "unevaluatedProperties", "unevaluatedItems"}
)

_DATA_ONLY_KEYS = frozenset(
    {"const", "enum", "default", "examples", "example", "dependentRequired"}
)


def _json_equals(left: Any, right: Any) -> bool:
    """Compare two JSON values using JSON Schema equality semantics."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equals(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equals(left[k], right[k]) for k in left
        )
    return type(left) is type(right) and left == right


def _sanitize_component_name(raw: str, fallback: str = "Component") -> str:
    """Convert an arbitrary identifier into a valid OpenAPI 3.1 component key."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw).strip("_")
    return cleaned if cleaned and _OPENAPI_COMPONENT_NAME_RE.fullmatch(cleaned) else fallback


def _unique_name(candidate: str, used: set[str]) -> str:
    """Return a deterministic collision-free name and record it in `used`."""
    name = candidate
    suffix = 2
    while name in used:
        name = f"{candidate}_{suffix}"
        suffix += 1
    used.add(name)
    return name


def _make_nullable(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of `schema` that additionally permits JSON `null`."""
    out = copy.deepcopy(schema)
    if "enum" in out and isinstance(out["enum"], list):
        if not any(v is None for v in out["enum"]):
            out["enum"] = [*out["enum"], None]
    if "const" in out and out["const"] is not None:
        const_val = out.pop("const")
        out["enum"] = [const_val, None]
        if "type" in out and isinstance(out["type"], str) and out["type"] != "null":
            out["type"] = [out["type"], "null"]
        return out

    if "type" in out:
        raw_type = out["type"]
        if isinstance(raw_type, str):
            if raw_type != "null":
                out["type"] = [raw_type, "null"]
        elif isinstance(raw_type, list):
            if "null" not in raw_type:
                out["type"] = [*raw_type, "null"]
        return out

    if "anyOf" in out and isinstance(out["anyOf"], list):
        if not any(
            isinstance(s, dict) and s.get("type") == "null" for s in out["anyOf"]
        ):
            out["anyOf"] = [*out["anyOf"], {"type": "null"}]
        return out

    if not out:
        return out

    return {"anyOf": [out, {"type": "null"}]}


def _index_anchors_and_ids(
    node: Any,
    ptr: tuple[str, ...],
    anchors: dict[str, tuple[tuple[str, ...], Any]],
    local_ids: dict[str, tuple[tuple[str, ...], Any]],
) -> None:
    """Index `$anchor`, `$dynamicAnchor`, and `$defs` `$id` entries in a schema tree."""
    if not isinstance(node, dict):
        return

    for anchor_key in ("$anchor", "$dynamicAnchor"):
        anchor_val = node.get(anchor_key)
        if isinstance(anchor_val, str) and anchor_val:
            anchors.setdefault(anchor_val, (ptr, node))

    id_val = node.get("$id")
    if isinstance(id_val, str) and id_val:
        if id_val.startswith("#") and len(id_val) > 1:
            anchors.setdefault(id_val[1:], (ptr, node))
        elif ptr:
            local_ids.setdefault(id_val, (ptr, node))

    for def_container in ("$defs", "definitions"):
        defs_obj = node.get(def_container)
        if isinstance(defs_obj, dict):
            for k, sub in defs_obj.items():
                _index_anchors_and_ids(sub, (*ptr, def_container, k), anchors, local_ids)

    for key in _SINGLE_SUBSCHEMA_KEYS | _BOOL_PRESERVED_SUBSCHEMA_KEYS:
        if key in node:
            _index_anchors_and_ids(node[key], (*ptr, key), anchors, local_ids)

    if "items" in node:
        items_val = node["items"]
        if isinstance(items_val, list):
            for idx, item in enumerate(items_val):
                _index_anchors_and_ids(item, (*ptr, "items", str(idx)), anchors, local_ids)
        else:
            _index_anchors_and_ids(items_val, (*ptr, "items"), anchors, local_ids)

    if "additionalItems" in node:
        _index_anchors_and_ids(
            node["additionalItems"], (*ptr, "additionalItems"), anchors, local_ids
        )

    for key in _LIST_SUBSCHEMA_KEYS:
        sub_list = node.get(key)
        if isinstance(sub_list, list):
            for idx, item in enumerate(sub_list):
                _index_anchors_and_ids(item, (*ptr, key, str(idx)), anchors, local_ids)

    for key in _MAP_SUBSCHEMA_KEYS:
        sub_map = node.get(key)
        if isinstance(sub_map, dict):
            for prop_key, prop_sub in sub_map.items():
                _index_anchors_and_ids(
                    prop_sub, (*ptr, key, prop_key), anchors, local_ids
                )


def _resolve_local_ref(
    ref: Any,
    root_schema: dict[str, Any],
    anchors: dict[str, tuple[tuple[str, ...], Any]],
    local_ids: dict[str, tuple[tuple[str, ...], Any]],
) -> tuple[tuple[str, ...], dict[str, Any] | bool]:
    """Resolve a local Draft 2020-12 `$ref` without performing any network or disk I/O."""
    if not isinstance(ref, str) or not ref:
        raise ValueError(f"$ref must be a non-empty string, got {ref!r}")

    if ref == "#":
        return (), root_schema

    if ref.startswith("#/"):
        pointer = urllib.parse.unquote(ref[2:])
        raw_tokens = pointer.split("/")
        tokens: list[str] = []
        current: Any = root_schema
        in_map_entry = False

        for raw_token in raw_tokens:
            token = raw_token.replace("~1", "/").replace("~0", "~")
            if not in_map_entry and token in _DATA_ONLY_KEYS:
                raise ValueError(f"$ref {ref!r} points into non-schema data keyword {token!r}")

            if isinstance(current, dict) and token in current:
                was_map_container = not in_map_entry and token in (
                    _MAP_SUBSCHEMA_KEYS | {"$defs", "definitions"}
                )
                current = current[token]
                in_map_entry = was_map_container
                tokens.append(token)
            elif isinstance(current, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", token):
                    raise ValueError(f"Unresolvable array index in $ref {ref!r}")
                idx = int(token)
                if idx >= len(current):
                    raise ValueError(f"Out-of-range array index in $ref {ref!r}")
                current = current[idx]
                in_map_entry = False
                tokens.append(token)
            else:
                raise ValueError(f"Unresolvable local $ref: {ref!r}")

        if not isinstance(current, (dict, bool)):
            raise ValueError(
                f"$ref {ref!r} resolved to invalid schema type {type(current).__name__}"
            )
        return tuple(tokens), current

    if ref.startswith("#"):
        anchor = urllib.parse.unquote(ref[1:])
        if anchor in anchors:
            ptr, target = anchors[anchor]
            if isinstance(target, (dict, bool)):
                return ptr, target
        raise ValueError(f"Unresolvable local $anchor $ref: {ref!r}")

    if ref in local_ids:
        ptr, target = local_ids[ref]
        if isinstance(target, (dict, bool)):
            return ptr, target

    raise ValueError(f"External or unresolvable $ref is not supported: {ref!r}")


def _validate_and_normalize_type(raw_type: Any) -> str | list[str]:
    """Validate a JSON Schema `type` value and normalize union lists."""
    if isinstance(raw_type, str):
        if raw_type not in _VALID_JSON_TYPES:
            raise ValueError(f"Unsupported JSON Schema type: {raw_type!r}")
        return raw_type

    if isinstance(raw_type, list):
        if not raw_type:
            raise ValueError("JSON Schema 'type' list must not be empty")
        deduped: list[str] = []
        for item in raw_type:
            if not isinstance(item, str) or item not in _VALID_JSON_TYPES:
                raise ValueError(f"Unsupported JSON Schema type in union: {item!r}")
            if item not in deduped:
                deduped.append(item)
        return deduped[0] if len(deduped) == 1 else deduped

    raise ValueError(f"JSON Schema 'type' must be a str or list, got {type(raw_type).__name__}")


def _merge_schemas(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge resolved `$ref` base schema with converted sibling keywords."""
    if not override:
        return copy.deepcopy(base)
    if not base:
        return copy.deepcopy(override)

    merged_meta: dict[str, Any] = {}
    base_core: dict[str, Any] = {}
    for k, v in base.items():
        if k in _ANNOTATION_KEYS:
            merged_meta[k] = copy.deepcopy(v)
        else:
            base_core[k] = copy.deepcopy(v)

    override_core: dict[str, Any] = {}
    for k, v in override.items():
        if k in _ANNOTATION_KEYS:
            merged_meta[k] = copy.deepcopy(v)
        else:
            override_core[k] = copy.deepcopy(v)

    if not override_core:
        return {**base_core, **merged_meta}

    # Attempt clean flat merge when constraints do not conflict.
    candidate = copy.deepcopy(base_core)
    can_flatten = True

    for k, v in override_core.items():
        if k not in candidate:
            if (k == "const" and "enum" in candidate) or (
                k == "enum" and "const" in candidate
            ):
                can_flatten = False
                break
            candidate[k] = v
        elif _json_equals(candidate[k], v):
            continue
        elif (
            k == "required"
            and isinstance(candidate[k], list)
            and isinstance(v, list)
        ):
            combined_req = list(candidate[k])
            for req in v:
                if req not in combined_req:
                    combined_req.append(req)
            candidate[k] = combined_req
        elif (
            k == "properties"
            and isinstance(candidate[k], dict)
            and isinstance(v, dict)
        ):
            merged_props = copy.deepcopy(candidate[k])
            for prop_name, prop_schema in v.items():
                if (
                    prop_name in merged_props
                    and isinstance(merged_props[prop_name], dict)
                    and isinstance(prop_schema, dict)
                ):
                    merged_props[prop_name] = _merge_schemas(
                        merged_props[prop_name], prop_schema
                    )
                else:
                    merged_props[prop_name] = prop_schema
            candidate[k] = merged_props
        elif (
            k in _LOWER_BOUND_KEYS
            and isinstance(candidate[k], (int, float))
            and not isinstance(candidate[k], bool)
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
        ):
            candidate[k] = max(candidate[k], v)
        elif (
            k in _UPPER_BOUND_KEYS
            and isinstance(candidate[k], (int, float))
            and not isinstance(candidate[k], bool)
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
        ):
            candidate[k] = min(candidate[k], v)
        else:
            can_flatten = False
            break

    if can_flatten:
        return {**candidate, **merged_meta}

    return {"allOf": [base_core, override_core], **merged_meta}


def _apply_openai_strict_mode(schema: dict[str, Any]) -> dict[str, Any]:
    """Transform an object/subschema tree to satisfy OpenAI Structured Outputs strict mode."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "$defs" and isinstance(v, dict):
            out["$defs"] = {
                dk: _apply_openai_strict_mode(dv) if isinstance(dv, dict) else dv
                for dk, dv in v.items()
            }
        elif k in _MAP_SUBSCHEMA_KEYS and isinstance(v, dict):
            out[k] = {
                pk: _apply_openai_strict_mode(pv) if isinstance(pv, dict) else pv
                for pk, pv in v.items()
            }
        elif k in _LIST_SUBSCHEMA_KEYS and isinstance(v, list):
            out[k] = [
                _apply_openai_strict_mode(item) if isinstance(item, dict) else item
                for item in v
            ]
        elif (
            k in (_SINGLE_SUBSCHEMA_KEYS | _BOOL_PRESERVED_SUBSCHEMA_KEYS | {"items"})
            and isinstance(v, dict)
        ):
            out[k] = _apply_openai_strict_mode(v)
        else:
            out[k] = copy.deepcopy(v)

    raw_type = out.get("type")
    is_object = (
        raw_type == "object"
        or (isinstance(raw_type, list) and "object" in raw_type)
        or (raw_type is None and ("properties" in out or "required" in out))
    )
    if is_object and "$ref" not in out:
        props = out.get("properties")
        props_dict = dict(props) if isinstance(props, dict) else {}
        orig_required = set(out.get("required", [])) if isinstance(out.get("required"), list) else set()

        strict_props: dict[str, Any] = {}
        for prop_key, prop_val in props_dict.items():
            if prop_key not in orig_required and isinstance(prop_val, dict):
                strict_props[prop_key] = _make_nullable(prop_val)
            else:
                strict_props[prop_key] = prop_val

        out["properties"] = strict_props
        out["required"] = list(strict_props.keys())
        out["additionalProperties"] = False

    return out


class _OpenAIToolConverter:
    """Convert a Draft 2020-12 schema into OpenAI function tool `parameters`."""

    def __init__(self, root_schema: dict[str, Any]) -> None:
        self.root_schema = root_schema
        self.anchors: dict[str, tuple[tuple[str, ...], Any]] = {}
        self.local_ids: dict[str, tuple[tuple[str, ...], Any]] = {}
        _index_anchors_and_ids(root_schema, (), self.anchors, self.local_ids)

        self.used_def_names: set[str] = set()
        self.ptr_to_def_name: dict[tuple[str, ...], str] = {}
        self.emitted_defs: dict[str, dict[str, Any]] = {}
        self.building_defs: set[tuple[str, ...]] = set()

    def convert_root(self) -> dict[str, Any]:
        converted = self._convert_node(
            self.root_schema,
            current_ptr=(),
            guarded_ancestors=frozenset(),
            unguarded_chain=frozenset(),
        )
        if "not" in converted and len(converted) == 1 and converted["not"] == {}:
            raise ValueError("Root OpenAI tool schema must describe a satisfiable object")

        root_type = converted.get("type")
        if root_type not in (None, "object"):
            raise ValueError(
                f"OpenAI tool parameters root schema must describe an object, got type {root_type!r}"
            )
        for non_obj_key in ("enum", "prefixItems", "items"):
            if non_obj_key in converted and root_type != "object":
                raise ValueError(
                    f"OpenAI tool parameters root schema must describe an object, found {non_obj_key!r}"
                )

        result: dict[str, Any] = {"type": "object"}
        for k, v in converted.items():
            if k != "type":
                result[k] = v
        if "properties" not in result or not isinstance(result["properties"], dict):
            result["properties"] = {}

        if self.emitted_defs:
            result["$defs"] = self.emitted_defs

        return result

    def _def_name_for_ptr(self, ptr: tuple[str, ...], target: Any) -> str:
        if ptr in self.ptr_to_def_name:
            return self.ptr_to_def_name[ptr]
        raw_hint = (
            target.get("title")
            if isinstance(target, dict) and isinstance(target.get("title"), str)
            else (ptr[-1] if ptr else "Root")
        )
        clean = re.sub(r"[^A-Za-z0-9_-]", "_", raw_hint).strip("_") or "Def"
        name = _unique_name(clean, self.used_def_names)
        self.ptr_to_def_name[ptr] = name
        return name

    def _resolve_ref_keyword(
        self, schema: dict[str, Any]
    ) -> tuple[str, tuple[str, ...], dict[str, Any] | bool] | None:
        if "$ref" in schema:
            ref = schema["$ref"]
            ptr, target = _resolve_local_ref(
                ref, self.root_schema, self.anchors, self.local_ids
            )
            return "$ref", ptr, target
        if "$dynamicRef" in schema:
            ref = schema["$dynamicRef"]
            ptr, target = _resolve_local_ref(
                ref, self.root_schema, self.anchors, self.local_ids
            )
            return "$dynamicRef", ptr, target
        return None

    def _convert_node(
        self,
        schema: Any,
        current_ptr: tuple[str, ...] | None,
        guarded_ancestors: frozenset[tuple[str, ...]],
        unguarded_chain: frozenset[tuple[str, ...]],
    ) -> dict[str, Any]:
        if isinstance(schema, bool):
            return {} if schema is True else {"not": {}}
        if not isinstance(schema, dict):
            raise TypeError(f"Schema node must be a dict or bool, got {type(schema).__name__}")

        ref_info = self._resolve_ref_keyword(schema)
        if ref_info is not None:
            ref_kw, target_ptr, target = ref_info
            next_unguarded = (
                unguarded_chain | {current_ptr}
                if current_ptr is not None
                else unguarded_chain
            )
            if target_ptr in next_unguarded:
                raise ValueError(f"Cyclic {ref_kw} detected without concrete schema definition")

            siblings_raw = {
                k: v
                for k, v in schema.items()
                if k not in (ref_kw, *_STRIPPED_META_KEYS)
            }
            siblings_conv = (
                self._convert_body(
                    siblings_raw,
                    current_ptr=None,
                    guarded_ancestors=guarded_ancestors,
                )
                if siblings_raw
                else {}
            )

            if target_ptr in guarded_ancestors:
                if target_ptr == ():
                    ref_schema: dict[str, Any] = {"$ref": "#"}
                else:
                    def_name = self._def_name_for_ptr(target_ptr, target)
                    if (
                        def_name not in self.emitted_defs
                        and target_ptr not in self.building_defs
                    ):
                        self.building_defs.add(target_ptr)
                        try:
                            self.emitted_defs[def_name] = self._convert_node(
                                target,
                                current_ptr=target_ptr,
                                guarded_ancestors=frozenset({target_ptr}),
                                unguarded_chain=frozenset(),
                            )
                        finally:
                            self.building_defs.discard(target_ptr)
                    ref_schema = {"$ref": f"#/$defs/{def_name}"}

                if not siblings_conv:
                    return ref_schema
                meta = {k: v for k, v in siblings_conv.items() if k in _ANNOTATION_KEYS}
                rest = {k: v for k, v in siblings_conv.items() if k not in _ANNOTATION_KEYS}
                if not rest:
                    return {**ref_schema, **meta}
                return {"allOf": [ref_schema, rest], **meta}

            resolved_base = self._convert_node(
                target,
                current_ptr=target_ptr,
                guarded_ancestors=guarded_ancestors,
                unguarded_chain=next_unguarded,
            )
            return _merge_schemas(resolved_base, siblings_conv)

        return self._convert_body(
            schema,
            current_ptr=current_ptr,
            guarded_ancestors=guarded_ancestors,
        )

    def _convert_body(
        self,
        schema: dict[str, Any],
        current_ptr: tuple[str, ...] | None,
        guarded_ancestors: frozenset[tuple[str, ...]],
    ) -> dict[str, Any]:
        child_guarded = (
            guarded_ancestors | {current_ptr}
            if current_ptr is not None
            else guarded_ancestors
        )

        working = {k: v for k, v in schema.items() if k not in _STRIPPED_META_KEYS}

        # Normalize Draft-04 / OAS 3.0 boolean exclusive bounds.
        if isinstance(working.get("exclusiveMinimum"), bool):
            is_excl = working.pop("exclusiveMinimum")
            if is_excl and "minimum" in working:
                working["exclusiveMinimum"] = working.pop("minimum")
        if isinstance(working.get("exclusiveMaximum"), bool):
            is_excl = working.pop("exclusiveMaximum")
            if is_excl and "maximum" in working:
                working["exclusiveMaximum"] = working.pop("maximum")

        # Normalize legacy Draft-07 tuple `items: [...]` + `additionalItems`.
        if isinstance(working.get("items"), list):
            tuple_items = working.pop("items")
            if "prefixItems" not in working:
                working["prefixItems"] = tuple_items
            if "additionalItems" in working:
                working["items"] = working.pop("additionalItems")
        elif "additionalItems" in working:
            add_items = working.pop("additionalItems")
            if "items" not in working and "prefixItems" in working:
                working["items"] = add_items

        nullable_flag = working.pop("nullable", None)

        out: dict[str, Any] = {}
        for key, val in working.items():
            if key == "type":
                out["type"] = _validate_and_normalize_type(val)
            elif key == "const":
                if "enum" in working and isinstance(working["enum"], list):
                    out["enum"] = (
                        [copy.deepcopy(val)]
                        if any(_json_equals(val, item) for item in working["enum"])
                        else []
                    )
                else:
                    out["enum"] = [copy.deepcopy(val)]
            elif key == "enum":
                if "const" not in working:
                    if not isinstance(val, list):
                        raise ValueError("JSON Schema 'enum' must be a list")
                    out["enum"] = copy.deepcopy(val)
            elif key in _DATA_ONLY_KEYS:
                out[key] = copy.deepcopy(val)
            elif key == "required":
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    raise ValueError("JSON Schema 'required' must be a list of strings")
                out["required"] = list(dict.fromkeys(val))
            elif key in _MAP_SUBSCHEMA_KEYS:
                if not isinstance(val, dict):
                    raise ValueError(f"JSON Schema {key!r} must be a dict")
                out[key] = {
                    prop_k: self._convert_node(
                        prop_v,
                        current_ptr=(*current_ptr, key, prop_k)
                        if current_ptr is not None
                        else None,
                        guarded_ancestors=child_guarded,
                        unguarded_chain=frozenset(),
                    )
                    for prop_k, prop_v in val.items()
                }
            elif key in _LIST_SUBSCHEMA_KEYS:
                if not isinstance(val, list):
                    raise ValueError(f"JSON Schema {key!r} must be a list")
                out[key] = [
                    self._convert_node(
                        sub_v,
                        current_ptr=(*current_ptr, key, str(idx))
                        if current_ptr is not None
                        else None,
                        guarded_ancestors=child_guarded,
                        unguarded_chain=frozenset(),
                    )
                    for idx, sub_v in enumerate(val)
                ]
            elif key in _SINGLE_SUBSCHEMA_KEYS:
                out[key] = self._convert_node(
                    val,
                    current_ptr=(*current_ptr, key) if current_ptr is not None else None,
                    guarded_ancestors=child_guarded,
                    unguarded_chain=frozenset(),
                )
            elif key in _BOOL_PRESERVED_SUBSCHEMA_KEYS:
                if isinstance(val, bool):
                    out[key] = val
                else:
                    out[key] = self._convert_node(
                        val,
                        current_ptr=(*current_ptr, key)
                        if current_ptr is not None
                        else None,
                        guarded_ancestors=child_guarded,
                        unguarded_chain=frozenset(),
                    )
            elif key == "items":
                if val is False:
                    out["items"] = False
                elif val is True:
                    out["items"] = {}
                else:
                    out["items"] = self._convert_node(
                        val,
                        current_ptr=(*current_ptr, "items")
                        if current_ptr is not None
                        else None,
                        guarded_ancestors=child_guarded,
                        unguarded_chain=frozenset(),
                    )
            else:
                out[key] = copy.deepcopy(val)

        # OpenAI function tool validator expects `items` on untyped arrays.
        out_type = out.get("type")
        is_array = out_type == "array" or (
            isinstance(out_type, list) and "array" in out_type
        )
        if is_array and "items" not in out and "prefixItems" not in out:
            out["items"] = {}

        if nullable_flag is True:
            out = _make_nullable(out)

        return out


class _OpenAPIComponentConverter:
    """Convert a Draft 2020-12 schema into OpenAPI 3.1 `components.schemas` entries."""

    def __init__(self, name: str, root_schema: dict[str, Any]) -> None:
        self.root_name = name
        self.root_schema = root_schema
        self.anchors: dict[str, tuple[tuple[str, ...], Any]] = {}
        self.local_ids: dict[str, tuple[tuple[str, ...], Any]] = {}
        _index_anchors_and_ids(root_schema, (), self.anchors, self.local_ids)

        self.used_names: set[str] = {name}
        self.ptr_to_name: dict[tuple[str, ...], str] = {(): name}
        self.pending_queue: list[tuple[tuple[str, ...], Any]] = []
        self.converted_components: dict[str, dict[str, Any]] = {}
        self.started_ptrs: set[tuple[str, ...]] = set()

    def convert(self) -> dict[str, dict[str, Any]]:
        # Unwrap any top-level `$ref` wrapper on the root schema before converting.
        root_node, root_ptr, root_siblings, root_aliased_ptrs = self._unwrap_root_refs()
        for aliased_ptr in root_aliased_ptrs:
            self.ptr_to_name[aliased_ptr] = self.root_name

        # Pre-assign deterministic component names for top-level $defs / definitions.
        top_defs: list[tuple[tuple[str, ...], Any]] = []
        for def_container in ("$defs", "definitions"):
            defs_map = self.root_schema.get(def_container)
            if isinstance(defs_map, dict):
                for def_key, def_schema in defs_map.items():
                    ptr = (def_container, def_key)
                    if ptr not in self.ptr_to_name:
                        comp_name = _unique_name(
                            _sanitize_component_name(def_key), self.used_names
                        )
                        self.ptr_to_name[ptr] = comp_name
                    top_defs.append((ptr, def_schema))

        self.started_ptrs.add(())
        self.started_ptrs.update(root_aliased_ptrs)

        root_converted = self._convert_body_or_bool(root_node, current_ptr=root_ptr)
        for sib_raw in reversed(root_siblings):
            sib_converted = self._convert_body(sib_raw, current_ptr=None)
            root_converted = _merge_schemas(root_converted, sib_converted)
        self.converted_components[self.root_name] = root_converted

        for ptr, def_schema in top_defs:
            if ptr not in self.started_ptrs:
                self._enqueue(ptr, def_schema)

        while self.pending_queue:
            ptr, target_schema = self.pending_queue.pop(0)
            comp_name = self.ptr_to_name[ptr]
            self.converted_components[comp_name] = self._convert_component_root(
                target_schema, ptr
            )

        return self.converted_components

    def _unwrap_root_refs(
        self,
    ) -> tuple[
        dict[str, Any] | bool,
        tuple[str, ...],
        list[dict[str, Any]],
        set[tuple[str, ...]],
    ]:
        """Resolve any top-level `$ref` wrapper on the root schema without converting early."""
        current: dict[str, Any] | bool = self.root_schema
        current_ptr: tuple[str, ...] = ()
        visited: set[tuple[str, ...]] = set()
        aliased_ptrs: set[tuple[str, ...]] = set()
        pending_siblings: list[dict[str, Any]] = []

        while isinstance(current, dict) and ("$ref" in current or "$dynamicRef" in current):
            ref_kw = "$ref" if "$ref" in current else "$dynamicRef"
            visited.add(current_ptr)
            target_ptr, target = _resolve_local_ref(
                current[ref_kw], self.root_schema, self.anchors, self.local_ids
            )
            if target_ptr in visited:
                raise ValueError(f"Cyclic {ref_kw} detected without concrete schema definition")

            siblings_raw = {
                k: v
                for k, v in current.items()
                if k not in (ref_kw, *_STRIPPED_META_KEYS)
            }
            if siblings_raw:
                pending_siblings.append(siblings_raw)
            elif not pending_siblings:
                aliased_ptrs.add(target_ptr)

            current = target
            current_ptr = target_ptr

        return current, current_ptr, pending_siblings, aliased_ptrs

    def _ensure_no_unguarded_cycle(
        self, start_ptr: tuple[str, ...], start_node: Any
    ) -> None:
        current = start_node
        current_ptr = start_ptr
        seen: set[tuple[str, ...]] = set()
        while isinstance(current, dict) and ("$ref" in current or "$dynamicRef" in current):
            ref_kw = "$ref" if "$ref" in current else "$dynamicRef"
            if current_ptr in seen:
                raise ValueError(f"Cyclic {ref_kw} detected without concrete schema definition")
            seen.add(current_ptr)
            current_ptr, current = _resolve_local_ref(
                current[ref_kw], self.root_schema, self.anchors, self.local_ids
            )

    def _component_name_for_ptr(self, ptr: tuple[str, ...], target: Any) -> str:
        if ptr in self.ptr_to_name:
            return self.ptr_to_name[ptr]
        raw_hint = (
            target.get("title")
            if isinstance(target, dict) and isinstance(target.get("title"), str)
            else (ptr[-1] if ptr else self.root_name)
        )
        comp_name = _unique_name(_sanitize_component_name(raw_hint), self.used_names)
        self.ptr_to_name[ptr] = comp_name
        return comp_name

    def _enqueue(self, ptr: tuple[str, ...], target: Any) -> str:
        comp_name = self._component_name_for_ptr(ptr, target)
        if ptr not in self.started_ptrs:
            self._ensure_no_unguarded_cycle(ptr, target)
            self.started_ptrs.add(ptr)
            self.pending_queue.append((ptr, target))
        return comp_name

    def _convert_component_root(
        self, schema: Any, ptr: tuple[str, ...]
    ) -> dict[str, Any]:
        self._ensure_no_unguarded_cycle(ptr, schema)
        return self._convert_node(schema, current_ptr=ptr)

    def _convert_body_or_bool(
        self, schema: Any, current_ptr: tuple[str, ...] | None
    ) -> dict[str, Any]:
        if isinstance(schema, bool):
            return {} if schema is True else {"not": {}}
        if not isinstance(schema, dict):
            raise TypeError(f"Schema node must be a dict or bool, got {type(schema).__name__}")
        return self._convert_body(schema, current_ptr=current_ptr)

    def _convert_node(
        self, schema: Any, current_ptr: tuple[str, ...] | None
    ) -> dict[str, Any]:
        if isinstance(schema, bool):
            return {} if schema is True else {"not": {}}
        if not isinstance(schema, dict):
            raise TypeError(f"Schema node must be a dict or bool, got {type(schema).__name__}")

        if "$ref" in schema or "$dynamicRef" in schema:
            ref_kw = "$ref" if "$ref" in schema else "$dynamicRef"
            target_ptr, target = _resolve_local_ref(
                schema[ref_kw], self.root_schema, self.anchors, self.local_ids
            )
            self._ensure_no_unguarded_cycle(target_ptr, target)
            comp_name = self._enqueue(target_ptr, target)

            siblings_raw = {
                k: v
                for k, v in schema.items()
                if k not in (ref_kw, *_STRIPPED_META_KEYS)
            }
            out_ref: dict[str, Any] = {"$ref": f"#/components/schemas/{comp_name}"}
            if siblings_raw:
                sib_conv = self._convert_body(siblings_raw, current_ptr=None)
                for k, v in sib_conv.items():
                    out_ref[k] = v
            return out_ref

        return self._convert_body(schema, current_ptr=current_ptr)

    def _convert_body(
        self, schema: dict[str, Any], current_ptr: tuple[str, ...] | None
    ) -> dict[str, Any]:
        # Lift any nested `$defs` / `definitions` if referenced later via _enqueue,
        # and strip standalone meta keywords from the OpenAPI 3.1 Schema Object.
        working = {k: v for k, v in schema.items() if k not in _STRIPPED_META_KEYS}

        # Normalize Draft-04 / OAS 3.0 boolean exclusive bounds to Draft 2020-12 / OAS 3.1.
        if isinstance(working.get("exclusiveMinimum"), bool):
            is_excl = working.pop("exclusiveMinimum")
            if is_excl and "minimum" in working:
                working["exclusiveMinimum"] = working.pop("minimum")
        if isinstance(working.get("exclusiveMaximum"), bool):
            is_excl = working.pop("exclusiveMaximum")
            if is_excl and "maximum" in working:
                working["exclusiveMaximum"] = working.pop("maximum")

        # Normalize legacy Draft-07 tuple `items: [...]` + `additionalItems` to Draft 2020-12.
        if isinstance(working.get("items"), list):
            tuple_items = working.pop("items")
            if "prefixItems" not in working:
                working["prefixItems"] = tuple_items
            if "additionalItems" in working:
                working["items"] = working.pop("additionalItems")
        elif "additionalItems" in working:
            add_items = working.pop("additionalItems")
            if "items" not in working and "prefixItems" in working:
                working["items"] = add_items

        # Normalize OpenAPI 3.0 `nullable: true` into OpenAPI 3.1 `type: [..., "null"]`.
        nullable_flag = working.pop("nullable", None)

        out: dict[str, Any] = {}
        for key, val in working.items():
            if key == "type":
                out["type"] = _validate_and_normalize_type(val)
            elif key == "enum":
                if not isinstance(val, list):
                    raise ValueError("JSON Schema 'enum' must be a list")
                out["enum"] = copy.deepcopy(val)
            elif key in _DATA_ONLY_KEYS:
                out[key] = copy.deepcopy(val)
            elif key == "required":
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    raise ValueError("JSON Schema 'required' must be a list of strings")
                out["required"] = list(dict.fromkeys(val))
            elif key in _MAP_SUBSCHEMA_KEYS:
                if not isinstance(val, dict):
                    raise ValueError(f"JSON Schema {key!r} must be a dict")
                out[key] = {
                    prop_k: self._convert_node(
                        prop_v,
                        current_ptr=(*current_ptr, key, prop_k)
                        if current_ptr is not None
                        else None,
                    )
                    for prop_k, prop_v in val.items()
                }
            elif key in _LIST_SUBSCHEMA_KEYS:
                if not isinstance(val, list):
                    raise ValueError(f"JSON Schema {key!r} must be a list")
                out[key] = [
                    self._convert_node(
                        sub_v,
                        current_ptr=(*current_ptr, key, str(idx))
                        if current_ptr is not None
                        else None,
                    )
                    for idx, sub_v in enumerate(val)
                ]
            elif key in _SINGLE_SUBSCHEMA_KEYS:
                out[key] = self._convert_node(
                    val,
                    current_ptr=(*current_ptr, key) if current_ptr is not None else None,
                )
            elif key in _BOOL_PRESERVED_SUBSCHEMA_KEYS:
                if isinstance(val, bool):
                    out[key] = val
                else:
                    out[key] = self._convert_node(
                        val,
                        current_ptr=(*current_ptr, key)
                        if current_ptr is not None
                        else None,
                    )
            elif key == "items":
                if val is False:
                    out["items"] = False
                elif val is True:
                    out["items"] = {}
                else:
                    out["items"] = self._convert_node(
                        val,
                        current_ptr=(*current_ptr, "items")
                        if current_ptr is not None
                        else None,
                    )
            elif key == "discriminator" and isinstance(val, dict):
                disc = copy.deepcopy(val)
                mapping = disc.get("mapping")
                if isinstance(mapping, dict):
                    rewritten_mapping: dict[str, str] = {}
                    for disc_k, disc_v in mapping.items():
                        if isinstance(disc_v, str) and disc_v.startswith("#/$defs/"):
                            target_ptr, target = _resolve_local_ref(
                                disc_v, self.root_schema, self.anchors, self.local_ids
                            )
                            comp_name = self._enqueue(target_ptr, target)
                            rewritten_mapping[disc_k] = f"#/components/schemas/{comp_name}"
                        else:
                            rewritten_mapping[disc_k] = disc_v
                    disc["mapping"] = rewritten_mapping
                out["discriminator"] = disc
            else:
                out[key] = copy.deepcopy(val)

        if nullable_flag is True:
            out = _make_nullable(out)

        return out


def json_schema_to_openai_tool(
    name: str,
    description: str,
    schema: dict,
    *,
    strict: bool | None = None,
) -> dict:
    """Convert a JSON Schema Draft 2020-12 object `schema` into an OpenAI function tool.

    Returns ``{"type": "function", "function": {"name": ..., "description": ...,
    "parameters": ...}}``.

    Strips Draft 2020-12 document metadata (``$schema``, ``$id``, ``$anchor``,
    ``$comment``), resolves local JSON Pointer and ``$anchor`` ``$ref``s (merging
    sibling keywords cleanly while preserving recursive definitions under
    ``$defs``), normalizes ``const`` to ``enum``, and ensures array schemas
    define ``items`` or ``prefixItems``. When ``strict=True`` is supplied,
    enables OpenAI Structured Outputs strict mode (``additionalProperties: False``
    and full ``required`` lists with nullable optional fields).
    """
    if not isinstance(name, str):
        raise TypeError("name must be a str")
    if not _OPENAI_TOOL_NAME_RE.fullmatch(name):
        raise ValueError(
            "name must be 1-64 characters containing only ASCII letters, digits, '_' or '-'"
        )
    if not isinstance(description, str):
        raise TypeError("description must be a str")
    if not isinstance(schema, dict):
        raise TypeError("schema must be a dict")
    if strict is not None and not isinstance(strict, bool):
        raise TypeError("strict must be a bool or None")

    parameters = _OpenAIToolConverter(schema).convert_root()
    if strict is True:
        parameters = _apply_openai_strict_mode(parameters)

    function_def: dict[str, Any] = {
        "name": name,
        "description": description,
        "parameters": parameters,
    }
    if strict is not None:
        function_def["strict"] = strict

    return {
        "type": "function",
        "function": function_def,
    }


def json_schema_to_openapi_component(name: str, schema: dict) -> dict:
    """Convert a JSON Schema Draft 2020-12 `schema` into OpenAPI 3.1 component schemas.

    Returns a dictionary ``{name: root_component_schema, ...}`` suitable for
    merging directly into ``openapi_spec["components"]["schemas"]``.

    Lifts ``$defs`` (and legacy ``definitions``) into sibling OpenAPI 3.1
    component schemas, rewrites local JSON Pointer, ``$anchor``, and root ``#``
    ``$ref`` targets to ``#/components/schemas/<ComponentName>`` while preserving
    Draft 2020-12 ``$ref`` sibling keywords, strips standalone document metadata
    (``$schema``, ``$id``, ``$anchor``, ``$comment``), and normalizes boolean
    subschemas and legacy OpenAPI 3.0 ``nullable`` / boolean exclusive bounds to
    OpenAPI 3.1 (JSON Schema Draft 2020-12 dialect).
    """
    if not isinstance(name, str):
        raise TypeError("name must be a str")
    if not _OPENAPI_COMPONENT_NAME_RE.fullmatch(name):
        raise ValueError(
            "name must be a non-empty OpenAPI 3.1 component key matching ^[A-Za-z0-9._-]+$"
        )
    if not isinstance(schema, dict):
        raise TypeError("schema must be a dict")

    return _OpenAPIComponentConverter(name, schema).convert()


def openai_tool_to_json_schema(tool: dict) -> dict:
    """Extract and normalize a Draft 2020-12 JSON Schema from an OpenAI function tool."""
    if not isinstance(tool, dict):
        raise TypeError("tool must be a dict")
    if tool.get("type") != "function" or not isinstance(tool.get("function"), dict):
        raise ValueError("tool must be an OpenAI function tool dictionary")

    func = tool["function"]
    func_name = func.get("name")
    if not isinstance(func_name, str) or not func_name:
        raise ValueError("tool['function']['name'] must be a non-empty string")

    params = func.get("parameters")
    if not isinstance(params, dict):
        raise ValueError("tool['function']['parameters'] must be a dict")

    out: dict[str, Any] = {"$schema": DRAFT_2020_12_SCHEMA_URI}
    out.setdefault("title", params.get("title", func_name))
    desc = params.get("description") or func.get("description")
    if isinstance(desc, str) and desc:
        out["description"] = desc

    for k, v in params.items():
        if k not in ("$schema", "title", "description"):
            out[k] = copy.deepcopy(v)

    if "type" not in out:
        out["type"] = "object"
    return out


def _rewrite_component_refs_to_draft2020(
    node: Any,
    root_name: str,
    available_schemas: dict[str, Any],
    referenced_defs: list[str],
) -> Any:
    """Rewrite `#/components/schemas/<Name>` references back to Draft 2020-12 `$defs`."""
    if not isinstance(node, dict):
        return copy.deepcopy(node)

    out: dict[str, Any] = {}
    for key, val in node.items():
        if key == "$ref" and isinstance(val, str):
            prefix = "#/components/schemas/"
            if val.startswith(prefix):
                target_name = urllib.parse.unquote(val[len(prefix) :])
                if target_name not in available_schemas:
                    raise ValueError(f"Unresolvable OpenAPI component $ref: {val!r}")
                if target_name == root_name:
                    out["$ref"] = "#"
                else:
                    if target_name not in referenced_defs:
                        referenced_defs.append(target_name)
                    escaped = target_name.replace("~", "~0").replace("/", "~1")
                    out["$ref"] = f"#/$defs/{escaped}"
            else:
                out["$ref"] = val
        elif key in _DATA_ONLY_KEYS:
            out[key] = copy.deepcopy(val)
        elif key in _MAP_SUBSCHEMA_KEYS and isinstance(val, dict):
            out[key] = {
                pk: _rewrite_component_refs_to_draft2020(
                    pv, root_name, available_schemas, referenced_defs
                )
                for pk, pv in val.items()
            }
        elif key in _LIST_SUBSCHEMA_KEYS and isinstance(val, list):
            out[key] = [
                _rewrite_component_refs_to_draft2020(
                    item, root_name, available_schemas, referenced_defs
                )
                for item in val
            ]
        elif (
            key in (_SINGLE_SUBSCHEMA_KEYS | _BOOL_PRESERVED_SUBSCHEMA_KEYS | {"items"})
            and isinstance(val, dict)
        ):
            out[key] = _rewrite_component_refs_to_draft2020(
                val, root_name, available_schemas, referenced_defs
            )
        elif key == "discriminator" and isinstance(val, dict):
            disc = copy.deepcopy(val)
            mapping = disc.get("mapping")
            if isinstance(mapping, dict):
                prefix = "#/components/schemas/"
                rewritten_mapping: dict[str, str] = {}
                for disc_k, disc_v in mapping.items():
                    if isinstance(disc_v, str) and disc_v.startswith(prefix):
                        target_name = urllib.parse.unquote(disc_v[len(prefix) :])
                        if target_name not in available_schemas:
                            raise ValueError(
                                f"Unresolvable OpenAPI component $ref: {disc_v!r}"
                            )
                        if target_name == root_name:
                            rewritten_mapping[disc_k] = "#"
                        else:
                            if target_name not in referenced_defs:
                                referenced_defs.append(target_name)
                            escaped = target_name.replace("~", "~0").replace("/", "~1")
                            rewritten_mapping[disc_k] = f"#/$defs/{escaped}"
                    else:
                        rewritten_mapping[disc_k] = disc_v
                disc["mapping"] = rewritten_mapping
            out["discriminator"] = disc
        else:
            out[key] = copy.deepcopy(val)
    return out


def openapi_component_to_json_schema(
    component: dict, name: str | None = None
) -> dict:
    """Convert OpenAPI 3.1 component schemas back into a standalone Draft 2020-12 schema.

    Accepts ``{name: schema, ...}`` (as returned by
    :func:`json_schema_to_openapi_component`), ``{"schemas": {...}}``, or
    ``{"components": {"schemas": {...}}}``.
    """
    if not isinstance(component, dict):
        raise TypeError("component must be a dict")

    schemas_map: dict[str, Any]
    if (
        "components" in component
        and isinstance(component["components"], dict)
        and isinstance(component["components"].get("schemas"), dict)
    ):
        schemas_map = component["components"]["schemas"]
    elif (
        "schemas" in component
        and len(component) == 1
        and isinstance(component["schemas"], dict)
    ):
        schemas_map = component["schemas"]
    else:
        schemas_map = component

    if not schemas_map:
        raise ValueError("component schemas mapping must not be empty")

    target_name = name if name is not None else next(iter(schemas_map))
    if not isinstance(target_name, str) or target_name not in schemas_map:
        raise ValueError(f"Component schema {target_name!r} not found")

    root_comp = schemas_map[target_name]
    if not isinstance(root_comp, dict):
        raise TypeError(f"Component schema {target_name!r} must be a dict")

    referenced_defs: list[str] = []
    converted_root = _rewrite_component_refs_to_draft2020(
        root_comp, target_name, schemas_map, referenced_defs
    )

    defs_out: dict[str, Any] = {}
    idx = 0
    while idx < len(referenced_defs):
        def_name = referenced_defs[idx]
        idx += 1
        def_schema = schemas_map[def_name]
        if not isinstance(def_schema, dict):
            raise TypeError(f"Component schema {def_name!r} must be a dict")
        defs_out[def_name] = _rewrite_component_refs_to_draft2020(
            def_schema, target_name, schemas_map, referenced_defs
        )

    result: dict[str, Any] = {"$schema": DRAFT_2020_12_SCHEMA_URI}
    if defs_out:
        result["$defs"] = defs_out
    for k, v in converted_root.items():
        if k != "$schema":
            result[k] = v
    return result
