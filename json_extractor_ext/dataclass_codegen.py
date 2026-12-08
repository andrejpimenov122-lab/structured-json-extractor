"""Generate Python record definitions from JSON Schema objects."""

import keyword
import re
from urllib.parse import unquote


_SCALAR_TYPES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
}
_TYPE_NAMES = {
    "Any", "Literal", "Never", "NotRequired", "TypedDict", "Union", "None",
    "bool", "dict", "float", "int", "list", "str",
}


def schema_to_python_code(schema: dict, style: str = "dataclass") -> str:
    """Generate Python 3.11 source for an object schema and its nested records.

    Use ``style="typeddict"`` for TypedDicts. Annotations describe value types
    and field presence. JSON Schema validation constraints and defaults are
    outside the generated definitions.
    """
    if style not in ("dataclass", "typeddict", "TypedDict"):
        raise ValueError("style must be 'dataclass' or 'typeddict'")
    if not isinstance(schema, dict):
        raise TypeError("schema must be a JSON Schema object")
    return _Generator(schema, style == "dataclass").generate()


def _unique_name(name, used):
    candidate = name
    suffix = 2
    while candidate in used:
        candidate = f"{name}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _class_name(title, fallback):
    if not isinstance(title, str):
        return fallback
    words = re.findall(r"[A-Za-z0-9]+", title)
    name = "".join(word[:1].upper() + word[1:] for word in words)
    if not name:
        return fallback
    if name[0].isdigit():
        return f"Model{name}"
    return name


def _field_name(key):
    name = re.sub(r"[^A-Za-z_0-9]", "_", key)
    if not name or name[0].isdigit() or name.startswith("__"):
        return f"field_{name}"
    if keyword.iskeyword(name) or name == "_dataclass_field":
        return f"{name}_"
    return name


def _union(annotations):
    members = list(dict.fromkeys(annotations))
    if not members:
        return "Never"
    if "Any" in members:
        return "Any"
    if len(members) == 1:
        return members[0]
    return f"Union[{', '.join(members)}]"


def _literal(values):
    literals = []
    types = []
    other_types = {float: "float", list: "list[Any]", dict: "dict[str, Any]"}
    for value in values:
        if value is None or type(value) in (str, int, bool):
            literals.append(ascii(value))
        else:
            types.append(other_types.get(type(value), "Any"))
    if literals:
        types.insert(0, f"Literal[{', '.join(literals)}]")
    return _union(types)


class _Generator:
    def __init__(self, schema, dataclass):
        self.schema = schema
        self.dataclass = dataclass
        self.names = {}
        self.used_names = set(_TYPE_NAMES)
        self.active_records = set()
        self.active_annotations = set()
        self.definitions = []

    def generate(self):
        root = self._resolve(self.schema)
        if not isinstance(root, dict) or root.get("type") not in (None, "object"):
            raise ValueError("the root schema must describe an object")
        self._record(root, _class_name(self.schema.get("title"), "Root"))
        if self.dataclass:
            imports = (
                "from __future__ import annotations\n\n"
                "from dataclasses import dataclass, field as _dataclass_field\n"
                "from typing import Any, Literal, Never, Union"
            )
        else:
            imports = "from typing import Any, Literal, Never, NotRequired, TypedDict, Union"
        return "\n\n\n".join([imports, *self.definitions]) + "\n"

    def _resolve(self, schema):
        seen = set()
        while isinstance(schema, dict) and "$ref" in schema:
            ref = schema["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#") or ref in seen:
                return True
            seen.add(ref)
            pointer = unquote(ref[1:])
            if pointer and not pointer.startswith("/"):
                return True
            schema = self.schema
            for part in pointer[1:].split("/") if pointer else ():
                key = part.replace("~1", "/").replace("~0", "~")
                if isinstance(schema, dict) and key in schema:
                    schema = schema[key]
                elif isinstance(schema, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
                    index = int(key)
                    if index >= len(schema):
                        return True
                    schema = schema[index]
                else:
                    return True
        return schema

    def _annotation(self, schema, name_hint):
        schema = self._resolve(schema)
        if schema is False:
            return "Never"
        if not isinstance(schema, dict):
            return "Any"
        identity = id(schema)
        if identity in self.active_records:
            return self._record(schema, name_hint)
        if identity in self.active_annotations:
            return "Any"
        self.active_annotations.add(identity)
        try:
            for keyword_name in ("anyOf", "oneOf"):
                if keyword_name in schema:
                    return _union(self._annotation(item, name_hint) for item in schema[keyword_name])
            if "const" in schema:
                return _literal([schema["const"]])
            if "enum" in schema:
                return _literal(schema["enum"])
            kind = schema.get("type")
            if isinstance(kind, list):
                return _union(self._type(schema, item, name_hint) for item in kind)
            return self._type(schema, kind, name_hint)
        finally:
            self.active_annotations.remove(identity)

    def _type(self, schema, kind, name_hint):
        if kind in _SCALAR_TYPES:
            return _SCALAR_TYPES[kind]
        if kind == "array":
            item = self._annotation(schema.get("items", True), f"{name_hint}Item")
            return f"list[{item}]"
        if kind == "object" or (kind is None and "properties" in schema):
            if "properties" in schema:
                return self._record(schema, name_hint)
            value = self._annotation(schema.get("additionalProperties", True), f"{name_hint}Value")
            return f"dict[str, {value}]"
        return "Any"

    def _record(self, schema, name_hint):
        identity = id(schema)
        if identity in self.names:
            name = self.names[identity]
            return repr(name) if identity in self.active_records and not self.dataclass else name
        name = _unique_name(_class_name(schema.get("title"), name_hint), self.used_names)
        self.names[identity] = name
        self.active_records.add(identity)
        required = set(schema.get("required", []))
        properties = schema.get("properties", {})
        fields = [
            (key, self._annotation(value, name + _class_name(key, "Field")), key in required)
            for key, value in properties.items()
        ]
        self.active_records.remove(identity)
        if self.dataclass:
            definition = self._dataclass_definition(name, fields)
        else:
            definition = self._typeddict_definition(name, fields)
        self.definitions.append(definition)
        return name

    @staticmethod
    def _dataclass_definition(name, fields):
        used = {key for key, _, _ in fields if _field_name(key) == key}
        lines = ["@dataclass", f"class {name}:"]
        for key, annotation, required in sorted(fields, key=lambda field: not field[2]):
            field_name = _field_name(key)
            default = "" if required else " = None"
            if not required:
                annotation = _union([annotation, "None"])
            if field_name != key:
                field_name = _unique_name(field_name, used)
                arguments = f"metadata={{'json_name': {ascii(key)}}}"
                if not required:
                    arguments = f"default=None, {arguments}"
                default = f" = _dataclass_field({arguments})"
            lines.append(f"    {field_name}: {annotation}{default}")
        if not fields:
            lines.append("    pass")
        return "\n".join(lines)

    @staticmethod
    def _typeddict_definition(name, fields):
        annotations = [
            (key, annotation if required else f"NotRequired[{annotation}]")
            for key, annotation, required in fields
        ]
        if any(_field_name(key) != key for key, _ in annotations):
            lines = [f"{name} = TypedDict({name!r}, {{"]
            lines.extend(f"    {ascii(key)}: {annotation}," for key, annotation in annotations)
            lines.append("})")
        else:
            lines = [f"class {name}(TypedDict):"]
            lines.extend(f"    {key}: {annotation}" for key, annotation in annotations)
            if not fields:
                lines.append("    pass")
        return "\n".join(lines)
