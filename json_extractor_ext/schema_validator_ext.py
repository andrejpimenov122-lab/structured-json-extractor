"""JSON Schema Draft 2020-12 validator using only the Python 3.11+ standard library."""

from __future__ import annotations

import math
import re
import urllib.parse

_UNRESOLVED = object()


def _json_type_name(value: object) -> str:
    """Return the JSON Schema primitive type name for a Python value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: object, expected: str) -> bool:
    """Check whether `value` matches a single JSON Schema Draft 2020-12 primitive type."""
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and not math.isnan(value)
            and not math.isinf(value)
        )
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


def _json_equals(left: object, right: object) -> bool:
    """Compare two JSON values according to JSON Schema equality semantics.

    Ensures booleans do not compare equal to 0 or 1 while preserving `1 == 1.0`.
    """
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


def _find_anchor(node: object, anchor: str) -> object:
    """Search a schema tree for a `$anchor` or fragment `$id` matching `anchor`."""
    if isinstance(node, dict):
        if node.get("$anchor") == anchor or node.get("$id") == f"#{anchor}":
            return node
        for val in node.values():
            found = _find_anchor(val, anchor)
            if found is not _UNRESOLVED:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_anchor(item, anchor)
            if found is not _UNRESOLVED:
                return found
    return _UNRESOLVED


def _resolve_ref(ref: str, root_schema: dict) -> object:
    """Resolve a local JSON Pointer or `$anchor` `$ref` against `root_schema`."""
    if ref == "#":
        return root_schema

    if ref.startswith("#/"):
        pointer = urllib.parse.unquote(ref[2:])
        tokens = pointer.split("/")
        current: object = root_schema
        for raw_token in tokens:
            token = raw_token.replace("~1", "/").replace("~0", "~")
            if isinstance(current, dict) and token in current:
                current = current[token]
            elif isinstance(current, list):
                try:
                    idx = int(token)
                except ValueError:
                    return _UNRESOLVED
                if 0 <= idx < len(current):
                    current = current[idx]
                else:
                    return _UNRESOLVED
            else:
                return _UNRESOLVED
        return current

    if ref.startswith("#"):
        return _find_anchor(root_schema, urllib.parse.unquote(ref[1:]))

    defs = root_schema.get("$defs")
    if isinstance(defs, dict):
        for sub in defs.values():
            if isinstance(sub, dict) and sub.get("$id") == ref:
                return sub

    return _UNRESOLVED


def _make_error(path: str, keyword: str, message: str) -> dict:
    """Construct a normalized validation error record."""
    return {
        "path": path,
        "keyword": keyword,
        "message": message,
    }


def _validate_subschema(
    instance: object,
    schema: object,
    root_schema: dict,
    path: str,
    active_refs: frozenset[tuple[str, str]],
) -> list[dict]:
    """Internal Draft 2020-12 validator supporting dict and boolean schemas."""
    if isinstance(schema, bool):
        if schema is True:
            return []
        return [_make_error(path, "false", f"Boolean schema false rejected value at {path}")]

    if not isinstance(schema, dict):
        raise TypeError(f"Schema at {path} must be a dict or bool, got {type(schema).__name__}")

    errors: list[dict] = []

    # 1. $ref resolution (Draft 2020-12 allows sibling keywords alongside $ref)
    if "$ref" in schema:
        ref = schema["$ref"]
        if not isinstance(ref, str):
            errors.append(_make_error(path, "$ref", f"$ref at {path} must be a string"))
        elif (path, ref) in active_refs:
            errors.append(_make_error(path, "$ref", f"Cyclic $ref {ref!r} detected at {path}"))
        else:
            target = _resolve_ref(ref, root_schema)
            if target is _UNRESOLVED:
                errors.append(_make_error(path, "$ref", f"Unresolvable $ref {ref!r} at {path}"))
            else:
                errors.extend(
                    _validate_subschema(
                        instance,
                        target,
                        root_schema,
                        path,
                        active_refs | {(path, ref)},
                    )
                )

    # 2. Logical combinators: allOf, anyOf, oneOf, not, if/then/else
    if "allOf" in schema:
        subschemas = schema["allOf"]
        if isinstance(subschemas, list):
            for sub in subschemas:
                errors.extend(_validate_subschema(instance, sub, root_schema, path, active_refs))
        else:
            errors.append(_make_error(path, "allOf", f"'allOf' at {path} must be a list"))

    if "anyOf" in schema:
        subschemas = schema["anyOf"]
        if isinstance(subschemas, list):
            if not any(
                len(_validate_subschema(instance, sub, root_schema, path, active_refs)) == 0
                for sub in subschemas
            ):
                errors.append(
                    _make_error(
                        path,
                        "anyOf",
                        f"Value at {path} did not match any subschema in 'anyOf'",
                    )
                )
        else:
            errors.append(_make_error(path, "anyOf", f"'anyOf' at {path} must be a list"))

    if "oneOf" in schema:
        subschemas = schema["oneOf"]
        if isinstance(subschemas, list):
            match_count = sum(
                1
                for sub in subschemas
                if len(_validate_subschema(instance, sub, root_schema, path, active_refs)) == 0
            )
            if match_count != 1:
                errors.append(
                    _make_error(
                        path,
                        "oneOf",
                        f"Value at {path} matched {match_count} subschemas in 'oneOf' (expected 1)",
                    )
                )
        else:
            errors.append(_make_error(path, "oneOf", f"'oneOf' at {path} must be a list"))

    if "not" in schema:
        if len(_validate_subschema(instance, schema["not"], root_schema, path, active_refs)) == 0:
            errors.append(
                _make_error(path, "not", f"Value at {path} must not match subschema in 'not'")
            )

    if "if" in schema:
        cond_errors = _validate_subschema(instance, schema["if"], root_schema, path, active_refs)
        if len(cond_errors) == 0:
            if "then" in schema:
                errors.extend(
                    _validate_subschema(instance, schema["then"], root_schema, path, active_refs)
                )
        elif "else" in schema:
            errors.extend(
                _validate_subschema(instance, schema["else"], root_schema, path, active_refs)
            )

    # 3. Type (single or union type list)
    if "type" in schema:
        expected_raw = schema["type"]
        expected_types = [expected_raw] if isinstance(expected_raw, str) else list(expected_raw)
        if not any(_matches_type(instance, t) for t in expected_types):
            errors.append(
                _make_error(
                    path,
                    "type",
                    f"Expected type {expected_raw!r} at {path}, got {_json_type_name(instance)}",
                )
            )

    # 4. Value equality assertions: const & enum
    if "const" in schema:
        expected_const = schema["const"]
        if not _json_equals(instance, expected_const):
            errors.append(
                _make_error(
                    path,
                    "const",
                    f"Expected const {expected_const!r} at {path}, got {instance!r}",
                )
            )

    if "enum" in schema:
        enum_values = schema["enum"]
        if not isinstance(enum_values, list) or not any(
            _json_equals(instance, candidate) for candidate in enum_values
        ):
            errors.append(
                _make_error(
                    path,
                    "enum",
                    f"Value {instance!r} at {path} is not in enum {enum_values!r}",
                )
            )

    # 5. Numeric constraints
    if _matches_type(instance, "number"):
        assert isinstance(instance, (int, float))
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(
                _make_error(
                    path,
                    "minimum",
                    f"Value {instance} at {path} is less than minimum {schema['minimum']}",
                )
            )
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(
                _make_error(
                    path,
                    "maximum",
                    f"Value {instance} at {path} exceeds maximum {schema['maximum']}",
                )
            )
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            errors.append(
                _make_error(
                    path,
                    "exclusiveMinimum",
                    f"Value {instance} at {path} must be > {schema['exclusiveMinimum']}",
                )
            )
        if "exclusiveMaximum" in schema and instance >= schema["exclusiveMaximum"]:
            errors.append(
                _make_error(
                    path,
                    "exclusiveMaximum",
                    f"Value {instance} at {path} must be < {schema['exclusiveMaximum']}",
                )
            )

    # 6. String constraints
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(
                _make_error(
                    path,
                    "minLength",
                    f"String length {len(instance)} at {path} is less than minLength {schema['minLength']}",
                )
            )
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(
                _make_error(
                    path,
                    "maxLength",
                    f"String length {len(instance)} at {path} exceeds maxLength {schema['maxLength']}",
                )
            )
        if "pattern" in schema:
            pattern = schema["pattern"]
            try:
                matched = re.search(pattern, instance) is not None
            except re.error as exc:
                errors.append(
                    _make_error(path, "pattern", f"Invalid regex pattern {pattern!r}: {exc}")
                )
            else:
                if not matched:
                    errors.append(
                        _make_error(
                            path,
                            "pattern",
                            f"String {instance!r} at {path} does not match pattern {pattern!r}",
                        )
                    )

    # 7. Array constraints
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(
                _make_error(
                    path,
                    "minItems",
                    f"Array length {len(instance)} at {path} is less than minItems {schema['minItems']}",
                )
            )
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(
                _make_error(
                    path,
                    "maxItems",
                    f"Array length {len(instance)} at {path} exceeds maxItems {schema['maxItems']}",
                )
            )
        if schema.get("uniqueItems") is True:
            for idx, item in enumerate(instance):
                if any(_json_equals(item, prev) for prev in instance[:idx]):
                    errors.append(
                        _make_error(
                            path,
                            "uniqueItems",
                            f"Duplicate array item {item!r} at {path}[{idx}]",
                        )
                    )
                    break

        start_idx = 0
        if "prefixItems" in schema and isinstance(schema["prefixItems"], list):
            for idx, prefix_sub in enumerate(schema["prefixItems"]):
                if idx < len(instance):
                    errors.extend(
                        _validate_subschema(
                            instance[idx],
                            prefix_sub,
                            root_schema,
                            f"{path}[{idx}]",
                            active_refs,
                        )
                    )
            start_idx = len(schema["prefixItems"])

        if "items" in schema:
            items_schema = schema["items"]
            if items_schema is False:
                for idx in range(start_idx, len(instance)):
                    item_path = f"{path}[{idx}]"
                    errors.append(
                        _make_error(
                            item_path,
                            "items",
                            f"Additional array item at {item_path} is not allowed",
                        )
                    )
            elif items_schema is True:
                pass
            else:
                for idx in range(start_idx, len(instance)):
                    errors.extend(
                        _validate_subschema(
                            instance[idx],
                            items_schema,
                            root_schema,
                            f"{path}[{idx}]",
                            active_refs,
                        )
                    )

    # 8. Object constraints
    if isinstance(instance, dict):
        if "minProperties" in schema and len(instance) < schema["minProperties"]:
            errors.append(
                _make_error(
                    path,
                    "minProperties",
                    f"Object property count {len(instance)} at {path} is less than minProperties {schema['minProperties']}",
                )
            )
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            errors.append(
                _make_error(
                    path,
                    "maxProperties",
                    f"Object property count {len(instance)} at {path} exceeds maxProperties {schema['maxProperties']}",
                )
            )

        required_props = schema.get("required")
        if isinstance(required_props, list):
            for req_key in required_props:
                if req_key not in instance:
                    errors.append(
                        _make_error(
                            f"{path}.{req_key}",
                            "required",
                            f"Missing required property {req_key!r} at {path}",
                        )
                    )

        defined_props = schema.get("properties")
        props_map = defined_props if isinstance(defined_props, dict) else {}

        raw_pattern_props = schema.get("patternProperties")
        pattern_props_map = raw_pattern_props if isinstance(raw_pattern_props, dict) else {}

        additional = schema.get("additionalProperties", True)

        for key, val in instance.items():
            child_path = f"{path}.{key}"
            is_evaluated = False

            if key in props_map:
                is_evaluated = True
                errors.extend(
                    _validate_subschema(val, props_map[key], root_schema, child_path, active_refs)
                )

            for prop_pattern, prop_subschema in pattern_props_map.items():
                if re.search(prop_pattern, key):
                    is_evaluated = True
                    errors.extend(
                        _validate_subschema(
                            val, prop_subschema, root_schema, child_path, active_refs
                        )
                    )

            if not is_evaluated:
                if additional is False:
                    errors.append(
                        _make_error(
                            child_path,
                            "additionalProperties",
                            f"Additional property {key!r} is not allowed at {path}",
                        )
                    )
                elif additional is True:
                    pass
                else:
                    errors.extend(
                        _validate_subschema(val, additional, root_schema, child_path, active_refs)
                    )

    return errors


def validate_draft2020(
    instance: object,
    schema: dict,
    root_schema: dict | None = None,
    path: str = "$",
) -> list[dict]:
    """Validate `instance` against a JSON Schema Draft 2020-12 `schema`.

    Returns an empty list if valid, or a list of error dictionaries describing
    each violation (`{"path": ..., "keyword": ..., "message": ...}`).
    """
    if not isinstance(schema, (dict, bool)):
        raise TypeError(f"schema must be a dict, got {type(schema).__name__}")

    effective_root = root_schema if root_schema is not None else (schema if isinstance(schema, dict) else {})
    return _validate_subschema(
        instance=instance,
        schema=schema,
        root_schema=effective_root,
        path=path,
        active_refs=frozenset(),
    )
