# Structured JSON Extractor v0.3.0 — Schema Engine Reference

`structured-json-extractor` **v0.3.0** (`json_extractor_ext`) provides a deterministic, zero-dependency schema and payload processing engine built exclusively on the **Python 3.11+ standard library**. All operations execute locally in memory with zero external packages and zero network or disk I/O during schema resolution.

---

## Architecture Overview

| Module | Public API | Responsibility |
| :--- | :--- | :--- |
| `json_extractor_ext.json_repair` | `repair_llm_json` | Deterministic repair of malformed LLM JSON outputs with an explicit audit log of applied transformations. |
| `json_extractor_ext.schema_validator_ext` | `validate_draft2020` | JSON Schema Draft 2020-12 validation supporting local `$ref`/`$anchor`, combinators, conditionals, `prefixItems`, and strict JSON equality. |
| `json_extractor_ext.pii_redactor` | `redact_pii`, `restore_pii` | Reversible, referentially consistent pseudonymization for bearer tokens, emails, IBANs, IPv4 addresses, and phone numbers. |
| `json_extractor_ext.openapi_converter` | `json_schema_to_openai_tool`, `openai_tool_to_json_schema`, `json_schema_to_openapi_component`, `openapi_component_to_json_schema` | Bidirectional conversion between JSON Schema Draft 2020-12, OpenAI Function Tools (including Structured Outputs `strict` mode), and OpenAPI 3.1 Component Schemas. |
| `json_extractor_ext.dataclass_codegen` | `schema_to_python_code` | Python 3.11+ `@dataclass` and `TypedDict` source code generation from JSON Schema objects, including nested records and `$ref` handling. |

Companion modules in `json_extractor_ext` (`confidence_scorer.score_extraction_confidence` and `jsonl_stream_processor.process_jsonl_lines`) build directly on `repair_llm_json` and `validate_draft2020` for source-span anchoring and single-pass JSONL batch processing.

### Typical Pipeline Flow

```text
Raw Input Text
  │
  ▼
redact_pii() ──────────────────────► Pseudonymized Prompt + Mapping Table
  │                                            │
  ▼                                            │
json_schema_to_openai_tool(strict=True)        │
  │                                            │
  ▼                                            │
Raw LLM Output                                 │
  │                                            │
  ▼                                            │
repair_llm_json() ─────────────────► Parsed Object + Repair Tags
  │                                            │
  ▼                                            │
validate_draft2020() ──────────────► Validation Errors (empty if valid)
  │                                            │
  ▼                                            ▼
restore_pii() ◄────────────────────────────────┘
```

---

## 1. JSON Repair (`json_extractor_ext.json_repair`)

LLMs frequently wrap JSON payloads in Markdown code fences, prepend conversational prose, emit Python literals (`True`, `False`, `None`), leave trailing commas, or truncate closing brackets. `repair_llm_json` normalizes these malformations using a single-pass string-aware scanner while preserving content inside string literals.

### API Signature

```python
from json_extractor_ext.json_repair import repair_llm_json

def repair_llm_json(raw: str) -> tuple[object, list[str]]: ...
```

- **Parameters**:
  - `raw` (`str`): Raw JSON or LLM-generated text containing a JSON payload. Raises `TypeError` if `raw` is not a `str`.
- **Returns**:
  - `(parsed_obj, repairs)`: The deserialized Python value (`dict`, `list`, `str`, `int`, `float`, `bool`, or `None`) and an ordered, deduplicated list of repair tag strings.
  - Fast path: If `raw` is already valid JSON, `json.loads(raw)` returns immediately with `repairs == []`.
- **Exceptions**:
  - `TypeError`: If `raw` is not a `str`.
  - `json.JSONDecodeError`: If the input remains syntactically unrecoverable after normalization.

### Repair Stages & Audit Tags

When `json.loads(raw)` fails initially, `repair_llm_json` applies repairs in order and records each active transformation:

| Repair Tag | Condition & Behavior |
| :--- | :--- |
| `stripped_markdown_fences` | Extracts payload from fenced blocks (` ```json ... ``` `, inline fences preceding the first `{`/`[`, or unclosed leading ` ```json ` fences). |
| `trimmed_leading_text` | Removes non-whitespace conversational prose appearing before the first `{` or `[`. |
| `closed_unterminated_string` | Appends a closing `"` when a double-quoted string reaches EOF without termination. |
| `converted_single_quotes` | Converts `'...'` string literals into valid `"..."` JSON strings, unescaping `\'` to `'` and escaping embedded `"` to `\"`. |
| `removed_comments` | Strips `//` single-line comments outside string literals up to the next newline. |
| `normalized_python_literals` | Replaces standalone identifier-bounded `True`, `False`, and `None` tokens outside strings with `true`, `false`, and `null`. |
| `closed_unclosed_brackets` | Reconciles mismatched or truncated `{`/`[` containers using an internal delimiter stack, closing missing `}`/`]` tokens at mismatch points or EOF. |
| `trimmed_trailing_text` | Stops scanning once the root `{...}` or `[...]` container closes and drops any trailing prose. |
| `removed_trailing_commas` | Removes `,` tokens immediately preceding `}` or `]` (ignoring intervening whitespace) outside string literals. |

### Usage Example

```python
from json_extractor_ext.json_repair import repair_llm_json

raw_output = """Here is the extracted invoice:
```json
{
  'invoice_id': 'INV-2026-904', // primary identifier
  'paid': True,
  'notes': None,
  'line_items': [
    {'sku': 'A-10', 'qty': 2,},
  ]
```
Let me know if you need anything else!"""

parsed, repairs = repair_llm_json(raw_output)
# parsed == {
#     "invoice_id": "INV-2026-904",
#     "paid": True,
#     "notes": None,
#     "line_items": [{"sku": "A-10", "qty": 2}],
# }
# repairs == [
#     "stripped_markdown_fences",
#     "converted_single_quotes",
#     "removed_comments",
#     "normalized_python_literals",
#     "closed_unclosed_brackets",
#     "removed_trailing_commas",
# ]
```

---

## 2. Draft 2020-12 Validator (`json_extractor_ext.schema_validator_ext`)

`validate_draft2020` validates parsed Python instances against **JSON Schema Draft 2020-12** schemas (`dict` or `bool`) without external dependencies.

### API Signature

```python
from json_extractor_ext.schema_validator_ext import validate_draft2020

def validate_draft2020(
    instance: object,
    schema: dict,
    root_schema: dict | None = None,
    path: str = "$",
) -> list[dict]: ...
```

- **Parameters**:
  - `instance` (`object`): Parsed JSON value to validate.
  - `schema` (`dict | bool`): JSON Schema Draft 2020-12 schema object or boolean schema (`True` accepts all values; `False` rejects all values). Raises `TypeError` for other types.
  - `root_schema` (`dict | None`): Root document used for resolving local `$ref` targets. Defaults to `schema` when `schema` is a `dict`.
  - `path` (`str`): Root path prefix for error reporting (defaults to `"$"`).
- **Returns**:
  - `list[dict]`: Empty list `[]` if valid, or a list of structured violation records:
    ```python
    {"path": "$.items[1].amount", "keyword": "minimum", "message": "Value -5 at $.items[1].amount is less than minimum 0"}
    ```

### Supported Keywords & Semantics

1. **Boolean Schemas**:
   - `True` always passes; `False` emits keyword `"false"`.
2. **Local Reference Resolution (`$ref`)**:
   - Supports root `#`, JSON Pointers `#/...` (with RFC 6901 `~1` -> `/`, `~0` -> `~`, and URL percent-decoding), fragment anchors `#anchor` matching `$anchor` or `$id: "#anchor"`, and `$defs` subschemas matching `$id`.
   - Follows **Draft 2020-12 sibling semantics**: keywords alongside `$ref` in the same schema object are evaluated in addition to the referenced target.
   - Detects cyclic `$ref` loops at the same `(instance_path, ref)` pair and reports a `"$ref"` validation error instead of recursing infinitely.
3. **Logical Combinators & Conditionals**:
   - `allOf`, `anyOf`, `oneOf`, `not`, and `if` / `then` / `else`.
4. **Type & Equality Assertions**:
   - `type`: `"null"`, `"boolean"`, `"integer"`, `"number"`, `"string"`, `"array"`, `"object"`, or a union list (e.g., `["string", "null"]`).
   - Strict Python/JSON type separation: `bool` is never treated as `"integer"` or `"number"`; `NaN` and `±Inf` are rejected by `"number"`.
   - `const` and `enum`: Evaluated with JSON Schema equality (`True != 1`, `False != 0`, while `1 == 1.0` across numeric types).
5. **Numeric Constraints**:
   - `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`.
6. **String Constraints**:
   - `minLength`, `maxLength`, `pattern` (invalid regular expressions are caught and reported as `"pattern"` errors rather than raising `re.error`).
7. **Array & Tuple Constraints**:
   - `minItems`, `maxItems`, `uniqueItems` (using JSON Schema equality).
   - Draft 2020-12 `prefixItems` + `items`: Positional schemas in `prefixItems` validate `instance[0..k-1]`; `items` (`dict`, `True`, or `False`) validates remaining tail elements `instance[k..]`.
8. **Object Constraints**:
   - `minProperties`, `maxProperties`, `required` (missing keys reported at `f"{path}.{req_key}"`).
   - `properties`, `patternProperties`, and `additionalProperties` (`bool` or subschema). A key matched by either `properties` or `patternProperties` is marked evaluated and is not re-checked against `additionalProperties`.

### Usage Example

```python
from json_extractor_ext.schema_validator_ext import validate_draft2020

schema = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$defs": {
        "Money": {
            "type": "object",
            "required": ["currency", "amount"],
            "properties": {
                "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
                "amount": {"type": "number", "minimum": 0},
            },
            "additionalProperties": False,
        }
    },
    "type": "object",
    "required": ["id", "total"],
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "total": {"$ref": "#/$defs/Money"},
    },
}

errors = validate_draft2020({"id": "INV-1", "total": {"currency": "usd", "amount": -10}}, schema)
# [
#     {"path": "$.total.currency", "keyword": "pattern", "message": "String 'usd' at $.total.currency does not match pattern '^[A-Z]{3}$'"},
#     {"path": "$.total.amount", "keyword": "minimum", "message": "Value -10 at $.total.amount is less than minimum 0"},
# ]
```

---

## 3. PII Redactor (`json_extractor_ext.pii_redactor`)

`pii_redactor` provides deterministic, reversible pseudonymization so sensitive tokens can be masked before prompts leave an application boundary and restored after structured extraction.

### API Signatures

```python
from json_extractor_ext.pii_redactor import redact_pii, restore_pii

def redact_pii(text: str) -> tuple[str, dict[str, str]]: ...
def restore_pii(redacted_text: str, mapping: dict[str, str]) -> str: ...
```

- **`redact_pii(text)`**:
  - Scans `text` for non-overlapping PII spans and replaces each match with `[<CATEGORY>_<N>]` (1-indexed per category).
  - **Referential consistency**: Repeated occurrences of the exact same `(category, value)` reuse the same placeholder (e.g., `alice@example.com` always maps to `[EMAIL_1]` within a call).
  - Returns `(redacted_text, mapping)` where `mapping` maps `"[CATEGORY_N]"` -> original raw substring.
- **`restore_pii(redacted_text, mapping)`**:
  - Rehydrates placeholders in a **single compiled regex pass** sorted by descending placeholder length.
  - Prevents prefix collisions (`[EMAIL_1]` vs `[EMAIL_10]`) and prevents double-expansion if an original PII value itself resembles a placeholder.

### Detected Categories & Overlap Resolution

Candidate matches from all detectors are resolved deterministically by sorting on `(start_offset, -span_length, category_priority)` and greedily selecting non-overlapping spans:

| Priority | Category | Placeholder | Detection & Validation Rules |
| :---: | :--- | :--- | :--- |
| `0` | `BEARER` | `[BEARER_1]` | `Bearer <token>` / `bearer <token>` headers (base64url/JWT/opaque tokens, excluding trailing `.`). |
| `1` | `EMAIL` | `[EMAIL_1]` | Standard `local@domain.tld` addresses with word boundaries. |
| `2` | `IBAN` | `[IBAN_1]` | `[A-Z]{2}\d{2}` country/check header + alphanumeric BBAN (compact length 15–34 chars containing digits in the body). |
| `3` | `IPV4` | `[IPV4_1]` | Dotted-quad IPv4 octets (`0`–`255`) bounded against adjacent digits or dots. |
| `4` | `PHONE` | `[PHONE_1]` | International (`+...`) and formatted local phone numbers with 7–15 digits, explicitly rejecting `YYYY-MM-DD` / `DD.MM.YYYY` date strings. |

### Usage Example

```python
from json_extractor_ext.pii_redactor import redact_pii, restore_pii

raw_ticket = (
    "Customer alice@example.com (IP 192.168.1.42, phone +1 (415) 555-0199) "
    "confirmed payout to DE89 3704 0044 0532 0130 00. CC: alice@example.com."
)

redacted, mapping = redact_pii(raw_ticket)
# redacted == (
#     "Customer [EMAIL_1] (IP [IPV4_1], phone [PHONE_1]) "
#     "confirmed payout to [IBAN_1]. CC: [EMAIL_1]."
# )

restored = restore_pii(redacted, mapping)
assert restored == raw_ticket
```

---

## 4. OpenAPI 3.1 & OpenAI Tool Converter (`json_extractor_ext.openapi_converter`)

`openapi_converter` translates schemas bidirectionally between **JSON Schema Draft 2020-12**, **OpenAI Function Calling / Structured Outputs**, and **OpenAPI 3.1 `components.schemas`**, performing all `$ref` resolution locally in memory.

### API Signatures

```python
from json_extractor_ext.openapi_converter import (
    DRAFT_2020_12_SCHEMA_URI,
    json_schema_to_openai_tool,
    openai_tool_to_json_schema,
    json_schema_to_openapi_component,
    openapi_component_to_json_schema,
)

def json_schema_to_openai_tool(
    name: str,
    description: str,
    schema: dict,
    *,
    strict: bool | None = None,
) -> dict: ...

def openai_tool_to_json_schema(tool: dict) -> dict: ...

def json_schema_to_openapi_component(name: str, schema: dict) -> dict: ...

def openapi_component_to_json_schema(
    component: dict,
    name: str | None = None,
) -> dict: ...
```

### Conversion Behavior

#### Draft 2020-12 -> OpenAI Function Tool (`json_schema_to_openai_tool`)
- Validates `name` against `^[A-Za-z0-9_-]{1,64}$` and ensures the root schema describes a satisfiable `object`.
- Strips standalone Draft 2020-12 document metadata (`$schema`, `$id`, `$vocabulary`, `$comment`, `$anchor`, `$dynamicAnchor`, top-level `$defs`/`definitions`).
- **Inline & Recursive `$ref` Resolution**:
  - Resolves local `#`, `#/...`, `$anchor`, `$dynamicAnchor`, `$dynamicRef`, and local `$id` references.
  - Non-recursive references are inlined and merged cleanly with sibling keywords (tightening numeric/length bounds, combining `required`/`properties`, or wrapping in `allOf` when constraints conflict).
  - Recursive cycles guarded by concrete object/array ancestors are preserved under `parameters["$defs"]` (or `{"$ref": "#"}` for root recursion); unguarded `$ref` loops raise `ValueError`.
- Normalizes `const` to single-element `enum`, legacy boolean `exclusiveMinimum`/`exclusiveMaximum` to numeric bounds, Draft-07 tuple `items: [...]` + `additionalItems` to `prefixItems` + `items`, OpenAPI 3.0 `nullable: true` to union `"null"`, and injects `"items": {}` onto untyped arrays.
- **OpenAI Structured Outputs (`strict=True`)**:
  - Sets `"strict": True` on the function definition.
  - Recursively enforces `"additionalProperties": False` on every object schema, lists all property keys in `"required"`, and converts previously optional properties to nullable types (`type: [..., "null"]` or `anyOf: [..., {"type": "null"}]`).

#### OpenAI Function Tool -> Draft 2020-12 (`openai_tool_to_json_schema`)
- Validates the `{"type": "function", "function": {"name": ..., "parameters": ...}}` envelope and reconstructs a standalone schema with `"$schema": "https://json-schema.org/draft/2020-12/schema"`, `"title"`, `"description"`, and `"type": "object"`.

#### Draft 2020-12 <-> OpenAPI 3.1 Components (`json_schema_to_openapi_component` & `openapi_component_to_json_schema`)
- Validates `name` against `^[A-Za-z0-9._-]+$`.
- Lifts `$defs` (and legacy `definitions`) plus any referenced subschemas into flat sibling entries in `{name: root_schema, ...}`, suitable for merging directly into `openapi_doc["components"]["schemas"]`.
- Rewrites local `$ref`, `$dynamicRef`, `#` root refs, and `#/$defs/...` entries inside `discriminator.mapping` to `#/components/schemas/<ComponentName>`, preserving Draft 2020-12 `$ref` sibling keywords.
- Normalizes boolean schemas (`True` -> `{}`, `False` -> `{"not": {}}`), OpenAPI 3.0 `nullable: true`, boolean exclusive bounds, and legacy tuple `items`.
- `openapi_component_to_json_schema` accepts `{name: schema, ...}`, `{"schemas": {...}}`, or `{"components": {"schemas": {...}}}`, rewriting `#/components/schemas/<Name>` references back to `#` (if self-referencing root) or `#/$defs/<Name>` and emitting only reachable `$defs`.

### Usage Example

```python
from json_extractor_ext.openapi_converter import (
    json_schema_to_openai_tool,
    json_schema_to_openapi_component,
    openapi_component_to_json_schema,
)

invoice_schema = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$defs": {
        "LineItem": {
            "type": "object",
            "required": ["sku"],
            "properties": {
                "sku": {"type": "string"},
                "discount": {"type": "number"},
            },
        }
    },
    "type": "object",
    "required": ["invoice_id", "items"],
    "properties": {
        "invoice_id": {"type": "string"},
        "notes": {"type": "string"},
        "items": {"type": "array", "items": {"$ref": "#/$defs/LineItem"}},
    },
}

# 1. OpenAI Structured Outputs tool (strict=True)
tool = json_schema_to_openai_tool(
    name="extract_invoice",
    description="Extract structured invoice fields.",
    schema=invoice_schema,
    strict=True,
)
# tool["function"]["strict"] is True
# Optional "notes" and "discount" become ["string", "null"] and ["number", "null"]
# Every object has additionalProperties=False and all keys in required

# 2. OpenAPI 3.1 components.schemas round-trip
components = json_schema_to_openapi_component("Invoice", invoice_schema)
# Keys: {"Invoice": {...}, "LineItem": {...}} with $ref -> "#/components/schemas/LineItem"

round_tripped = openapi_component_to_json_schema({"components": {"schemas": components}}, name="Invoice")
```

---

## 5. Dataclass & TypedDict Codegen (`json_extractor_ext.dataclass_codegen`)

`schema_to_python_code` generates self-contained, syntactically valid **Python 3.11+** source code defining `@dataclass` classes or `TypedDict` types for a root JSON Schema object and all nested object schemas.

### API Signature

```python
from json_extractor_ext.dataclass_codegen import schema_to_python_code

def schema_to_python_code(schema: dict, style: str = "dataclass") -> str: ...
```

- **Parameters**:
  - `schema` (`dict`): Root JSON Schema describing an object (`type` is `"object"` or `None`). Raises `TypeError` if not a `dict`, or `ValueError` if the resolved root schema does not describe an object.
  - `style` (`str`): `"dataclass"` (default) or `"typeddict"` / `"TypedDict"`. Raises `ValueError` for unsupported styles.
- **Returns**:
  - `str`: Formatted Python 3.11+ module source with required `dataclasses` / `typing` imports and generated record definitions ordered bottom-up (nested child records emitted before parent records).

### Type Mapping & Identifier Rules

| JSON Schema Construct | Generated Python Annotation |
| :--- | :--- |
| `"string"`, `"integer"`, `"number"`, `"boolean"`, `"null"` | `str`, `int`, `float`, `bool`, `None` |
| `const` / `enum` (scalars `str`, `int`, `bool`, `None`) | `Literal[...]` (combined via `Union[...]` if floats/lists/dicts also appear) |
| `anyOf`, `oneOf`, or `type: [...]` list | `Union[T1, T2, ...]` (deduplicated; collapses to `Any` if any branch is `Any`) |
| `"array"` with `items` | `list[<ItemAnnotation>]` (`list[Any]` when `items` is omitted/`True`) |
| `"object"` with `properties` | Generated nested `@dataclass` or `TypedDict` class |
| `"object"` without `properties` | `dict[str, <AdditionalPropertiesAnnotation>]` |
| Boolean schema `False` / empty union | `Never` |
| Boolean schema `True` / unconstrained / external `$ref` | `Any` |

#### Field Presence, Sanitization & Recursion
- **Class Naming**: Derived from `schema["title"]` in PascalCase (falling back to `"Root"` or `<Parent><Field>`), prefixed with `Model` if starting with a digit, and deduplicated against builtin/typing symbols and previously emitted class names (`_2`, `_3`, ...).
- **Dataclass Fields (`style="dataclass"`)**:
  - Emits `from __future__ import annotations` for clean forward and self-recursive references.
  - Required fields appear first; optional fields follow with `Union[T, None] = None`.
  - Non-identifier JSON keys (e.g., `"content-type"`, `"2fa"`, `"__meta"`, or Python keywords like `"class"`) are sanitized to valid attribute names (`content_type`, `field_2fa`, `field___meta`, `class_`) and preserve their wire key via `_dataclass_field(metadata={'json_name': '...'})`.
- **TypedDict Fields (`style="typeddict"`)**:
  - Optional properties use `typing.NotRequired[T]`.
  - Uses class syntax `class Name(TypedDict):` when all keys are valid identifiers, automatically switching to functional syntax `Name = TypedDict('Name', {'raw-key': ...})` when any property requires escaping.
  - Self-recursive `TypedDict` references emit quoted forward annotations.

### Usage Example

```python
from json_extractor_ext.dataclass_codegen import schema_to_python_code

schema = {
    "title": "Invoice Payload",
    "type": "object",
    "required": ["invoice_id", "status"],
    "properties": {
        "invoice_id": {"type": "string"},
        "status": {"enum": ["draft", "paid", "void"]},
        "total-usd": {"type": "number"},
    },
}

code = schema_to_python_code(schema, style="dataclass")
print(code)
```

Generated output:

```python
from __future__ import annotations

from dataclasses import dataclass, field as _dataclass_field
from typing import Any, Literal, Never, Union


@dataclass
class InvoicePayload:
    invoice_id: str
    status: Literal['draft', 'paid', 'void']
    total_usd: Union[float, None] = _dataclass_field(default=None, metadata={'json_name': 'total-usd'})
```

---

## End-to-End Integration Example

The following Python 3.11+ snippet demonstrates combining all five v0.3.0 schema engine components without external dependencies:

```python
import json
from json_extractor_ext.dataclass_codegen import schema_to_python_code
from json_extractor_ext.json_repair import repair_llm_json
from json_extractor_ext.openapi_converter import json_schema_to_openai_tool
from json_extractor_ext.pii_redactor import redact_pii, restore_pii
from json_extractor_ext.schema_validator_ext import validate_draft2020

schema = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "SupportTicket",
    "type": "object",
    "required": ["contact_email", "severity"],
    "properties": {
        "contact_email": {"type": "string"},
        "severity": {"enum": ["low", "medium", "high"]},
    },
    "additionalProperties": False,
}

# 1. Generate OpenAI strict tool definition & local Python dataclass code
openai_tool = json_schema_to_openai_tool("extract_ticket", "Extract ticket metadata", schema, strict=True)
dataclass_src = schema_to_python_code(schema, style="dataclass")

# 2. Redact PII prior to sending unstructured text to an LLM
source_text = "Urgent outage reported by ops-lead@example.org from 10.0.4.15"
safe_prompt_text, pii_map = redact_pii(source_text)

# 3. Repair malformed LLM response and validate against Draft 2020-12
raw_llm_reply = "```json\n{'contact_email': '[EMAIL_1]', 'severity': 'high',}\n```"
extracted_redacted, repairs = repair_llm_json(raw_llm_reply)
errors = validate_draft2020(extracted_redacted, schema)
assert errors == []

# 4. Restore PII placeholders in the validated payload
final_payload = json.loads(restore_pii(json.dumps(extracted_redacted), pii_map))
assert final_payload == {"contact_email": "ops-lead@example.org", "severity": "high"}
```
