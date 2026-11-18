"""Structured JSON Extractor Space (v0.2.0) — Fast CPU & ZeroGPU Gradio App.

Zero heavy ML dependencies at build time: uses deterministic rule-based extraction,
source-span evidence tracking, explicit JSON Schema validation, and @spaces.GPU
compatibility with graceful CPU fallback.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

try:
    import spaces
    gpu_decorator = spaces.GPU(duration=60)
except ImportError:
    def gpu_decorator(fn):  # type: ignore[misc]
        return fn

PARSER_VERSION = "0.2.0"

SUPPORTED_SCHEMA_KEYWORDS = {
    "$schema",
    "title",
    "description",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "minItems",
    "maxItems",
    "enum",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
}

UNSUPPORTED_SCHEMA_KEYWORDS = {
    "$ref",
    "$defs",
    "definitions",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "if",
    "then",
    "else",
    "patternProperties",
    "dependentSchemas",
}

DEFAULT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "ExtractedDocumentRecord",
    "type": "object",
    "required": [
        "iso_dates",
        "monetary_amounts",
        "extracted_emails",
        "urls",
        "invoice_ids",
        "log_severity_counts",
        "line_count",
    ],
    "additionalProperties": False,
    "properties": {
        "iso_dates": {
            "type": "array",
            "items": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
        },
        "monetary_amounts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["raw", "currency", "amount"],
                "additionalProperties": False,
                "properties": {
                    "raw": {"type": "string", "minLength": 1},
                    "currency": {"type": "string", "minLength": 1},
                    "amount": {"type": "string", "pattern": r"^\d+(?:\.\d{1,2})?$"},
                },
            },
        },
        "extracted_emails": {
            "type": "array",
            "items": {"type": "string", "pattern": r"^[^@\s]+@[^@\s]+\.[^@\s]+$"},
        },
        "urls": {
            "type": "array",
            "items": {"type": "string", "pattern": r"^https?://"},
        },
        "invoice_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
        "log_severity_counts": {
            "type": "object",
            "required": ["critical", "error", "warning", "info", "debug"],
            "additionalProperties": False,
            "properties": {
                "critical": {"type": "integer", "minimum": 0},
                "error": {"type": "integer", "minimum": 0},
                "warning": {"type": "integer", "minimum": 0},
                "info": {"type": "integer", "minimum": 0},
                "debug": {"type": "integer", "minimum": 0},
            },
        },
        "line_count": {"type": "integer", "minimum": 0},
    },
}

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2,4})\b")
_AMOUNT_RE = re.compile(
    r"(?P<prefix>\$|€|£|\b(?:USD|EUR|GBP)\s+)"
    r"(?P<number>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)\b"
)
_AMBIGUOUS_AMOUNT_RE = re.compile(r"(?:\$|€|£)\d{1,3}(?:\.\d{3})+,\d{2}\b")
_INVOICE_ID_RE = re.compile(
    r"\b(?:(?:Invoice|INV)\s*(?:ID|No\.?|#|:|-)?\s*#?((?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{1,24})"
    r"|(INV-\d{2,4}-[A-Za-z0-9-]+|PO-\d{3,10}))\b",
    re.IGNORECASE,
)

_SEVERITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("critical", re.compile(r"\b(?:CRITICAL|FATAL)\b")),
    ("error", re.compile(r"\b(?:ERROR|ERR)\b")),
    ("warning", re.compile(r"\b(?:WARNING|WARN)\b")),
    ("info", re.compile(r"\bINFO\b")),
    ("debug", re.compile(r"\bDEBUG\b")),
]


def _currency_code(prefix: str) -> str:
    cleaned = prefix.strip().upper()
    return {"$": "USD", "€": "EUR", "£": "GBP"}.get(cleaned, cleaned)


def _find_unsupported_keywords(schema_node: Any, path: str = "$") -> list[str]:
    found: list[str] = []
    if isinstance(schema_node, dict):
        for key, val in schema_node.items():
            if key in UNSUPPORTED_SCHEMA_KEYWORDS:
                found.append(f"{path}.{key}")
            found.extend(_find_unsupported_keywords(val, f"{path}.{key}"))
    elif isinstance(schema_node, list):
        for idx, item in enumerate(schema_node):
            found.extend(_find_unsupported_keywords(item, f"{path}[{idx}]"))
    return found


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "null":
        return value is None
    return False


def _validate_node(value: Any, schema: dict[str, Any], pointer: str = "") -> list[str]:
    errors: list[str] = []
    loc = pointer or "/"

    if "type" in schema:
        expected_types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_matches_type(value, t) for t in expected_types):
            errors.append(
                f"{loc}: expected type {expected_types}, got {type(value).__name__}"
            )
            return errors

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{loc}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{loc}: string length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{loc}: string length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{loc}: value {value!r} does not match pattern {schema['pattern']!r}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{loc}: value {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{loc}: value {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{loc}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{loc}: array length {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_node(item, item_schema, f"{pointer}/{idx}"))

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for req_key in schema.get("required", []):
            if req_key not in value:
                errors.append(f"{pointer}/{req_key}: missing required property '{req_key}'")
        additional = schema.get("additionalProperties", True)
        for key, val in value.items():
            child_ptr = f"{pointer}/{key}"
            if key in props and isinstance(props[key], dict):
                errors.extend(_validate_node(val, props[key], child_ptr))
            elif additional is False:
                errors.append(f"{child_ptr}: unexpected additional property '{key}'")
            elif isinstance(additional, dict):
                errors.extend(_validate_node(val, additional, child_ptr))

    return errors


def validate_against_schema(payload: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """Validate an extracted payload against a JSON Schema subset with explicit error reporting."""
    if not isinstance(schema, dict):
        return {
            "valid": False,
            "supported_keywords": sorted(SUPPORTED_SCHEMA_KEYWORDS),
            "unsupported_keywords": [],
            "errors": ["Schema root must be a JSON object."],
        }

    unsupported = _find_unsupported_keywords(schema)
    if unsupported:
        return {
            "valid": False,
            "supported_keywords": sorted(SUPPORTED_SCHEMA_KEYWORDS),
            "unsupported_keywords": unsupported,
            "errors": [
                f"Unsupported JSON Schema keyword(s): {', '.join(unsupported)}. "
                "Rejected before inference rather than silently weakening constraints."
            ],
        }

    errors = _validate_node(payload, schema, "")
    return {
        "valid": len(errors) == 0,
        "supported_keywords": sorted(SUPPORTED_SCHEMA_KEYWORDS),
        "unsupported_keywords": [],
        "errors": errors,
    }


def extract_structured_payload(
    raw_text: str,
    schema_json: str | None = None,
) -> dict[str, Any]:
    """Deterministically extract structured fields, source spans, and schema validation."""
    if not isinstance(raw_text, str):
        raise TypeError("raw_text must be a string")

    evidence: list[dict[str, Any]] = []
    warnings: list[str] = []

    # 1. ISO dates (validated calendar date)
    iso_dates: list[str] = []
    for match in _ISO_DATE_RE.finditer(raw_text):
        candidate = match.group(1)
        try:
            datetime.date.fromisoformat(candidate)
        except ValueError:
            warnings.append(f"Ignored invalid calendar ISO-like token '{candidate}' at offset {match.start()}.")
            continue
        if candidate not in iso_dates:
            idx = len(iso_dates)
            iso_dates.append(candidate)
            evidence.append(
                {
                    "json_pointer": f"/iso_dates/{idx}",
                    "raw": candidate,
                    "start": match.start(1),
                    "end": match.end(1),
                    "rule": "iso_date_v1",
                }
            )

    for match in _SLASH_DATE_RE.finditer(raw_text):
        warnings.append(
            f"Ambiguous non-ISO date '{match.group(1)}' at offset {match.start(1)}; left unparsed for manual review."
        )

    # 2. Monetary amounts (Decimal normalized)
    monetary_amounts: list[dict[str, str]] = []
    for match in _AMOUNT_RE.finditer(raw_text):
        raw_token = match.group(0)
        currency = _currency_code(match.group("prefix"))
        num_str = match.group("number").replace(",", "")
        try:
            dec = Decimal(num_str)
        except InvalidOperation:
            warnings.append(f"Could not parse monetary amount '{raw_token}' at offset {match.start()}.")
            continue
        normalized = f"{dec:.2f}" if "." in num_str else str(dec)
        idx = len(monetary_amounts)
        monetary_amounts.append(
            {
                "raw": raw_token,
                "currency": currency,
                "amount": normalized,
            }
        )
        evidence.append(
            {
                "json_pointer": f"/monetary_amounts/{idx}",
                "raw": raw_token,
                "start": match.start(),
                "end": match.end(),
                "rule": "currency_decimal_v1",
            }
        )

    for match in _AMBIGUOUS_AMOUNT_RE.finditer(raw_text):
        warnings.append(
            f"Ambiguous locale decimal/thousands separator '{match.group(0)}' at offset {match.start()}; flagged for review."
        )

    # 3. Emails (deduplicated & sorted)
    email_first_match: dict[str, re.Match[str]] = {}
    for match in _EMAIL_RE.finditer(raw_text):
        email = match.group(0)
        if email not in email_first_match:
            email_first_match[email] = match
    extracted_emails = sorted(email_first_match.keys())
    for idx, email in enumerate(extracted_emails):
        m = email_first_match[email]
        evidence.append(
            {
                "json_pointer": f"/extracted_emails/{idx}",
                "raw": email,
                "start": m.start(),
                "end": m.end(),
                "rule": "email_v1",
            }
        )

    # 4. URLs
    urls: list[str] = []
    for match in _URL_RE.finditer(raw_text):
        raw_url = match.group(0).rstrip(".,;:!?")
        end_offset = match.start() + len(raw_url)
        if raw_url not in urls:
            idx = len(urls)
            urls.append(raw_url)
            evidence.append(
                {
                    "json_pointer": f"/urls/{idx}",
                    "raw": raw_url,
                    "start": match.start(),
                    "end": end_offset,
                    "rule": "http_url_v1",
                }
            )

    # 5. Invoice / PO IDs
    invoice_ids: list[str] = []
    for match in _INVOICE_ID_RE.finditer(raw_text):
        inv_id = (match.group(1) or match.group(2) or "").strip()
        if not inv_id:
            continue
        group_idx = 1 if match.group(1) else 2
        if inv_id not in invoice_ids:
            idx = len(invoice_ids)
            invoice_ids.append(inv_id)
            evidence.append(
                {
                    "json_pointer": f"/invoice_ids/{idx}",
                    "raw": match.group(group_idx),
                    "start": match.start(group_idx),
                    "end": match.end(group_idx),
                    "rule": "invoice_id_v1",
                }
            )

    # 6. Log severity counts (per line)
    severity_counts = {
        "critical": 0,
        "error": 0,
        "warning": 0,
        "info": 0,
        "debug": 0,
    }
    non_empty_lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    for line in non_empty_lines:
        for key, pattern in _SEVERITY_PATTERNS:
            if pattern.search(line):
                severity_counts[key] += 1
                break

    data = {
        "iso_dates": iso_dates,
        "monetary_amounts": monetary_amounts,
        "extracted_emails": extracted_emails,
        "urls": urls,
        "invoice_ids": invoice_ids,
        "log_severity_counts": severity_counts,
        "line_count": len(non_empty_lines),
    }

    # 7. Schema parsing & validation
    if schema_json and schema_json.strip():
        try:
            schema_obj = json.loads(schema_json)
            schema_validation = validate_against_schema(data, schema_obj)
            schema_raw_for_hash = schema_json.strip()
        except json.JSONDecodeError as exc:
            schema_validation = {
                "valid": False,
                "supported_keywords": sorted(SUPPORTED_SCHEMA_KEYWORDS),
                "unsupported_keywords": [],
                "errors": [f"Invalid schema JSON: {exc}"],
            }
            schema_raw_for_hash = schema_json
    else:
        schema_validation = validate_against_schema(data, DEFAULT_SCHEMA)
        schema_raw_for_hash = json.dumps(DEFAULT_SCHEMA, sort_keys=True)

    return {
        "data": data,
        "schema_validation": schema_validation,
        "warnings": warnings,
        "evidence": evidence,
        "replay_metadata": {
            "parser_version": PARSER_VERSION,
            "mode": "deterministic-rules",
            "input_sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
            "schema_sha256": hashlib.sha256(schema_raw_for_hash.encode("utf-8")).hexdigest(),
        },
    }


@gpu_decorator
def extract_structured_fields(
    raw_text: str,
    schema_json: str | None = None,
) -> str:
    """Gradio inference entrypoint returning formatted JSON output."""
    result = extract_structured_payload(raw_text, schema_json=schema_json)
    return json.dumps(result, indent=2, ensure_ascii=False)


def _extract_for_ui(raw_text: str, schema_json: str) -> tuple[str, str, str]:
    result = extract_structured_payload(raw_text, schema_json=schema_json)
    data_str = json.dumps(result["data"], indent=2, ensure_ascii=False)
    val_str = json.dumps(
        {
            "schema_validation": result["schema_validation"],
            "warnings": result["warnings"],
        },
        indent=2,
        ensure_ascii=False,
    )
    evidence_str = json.dumps(
        {
            "replay_metadata": result["replay_metadata"],
            "evidence": result["evidence"],
        },
        indent=2,
        ensure_ascii=False,
    )
    return data_str, val_str, evidence_str


def create_demo():
    import gradio as gr

    default_schema_str = json.dumps(DEFAULT_SCHEMA, indent=2)
    sample_invoice = (
        "2026-11-18 — Invoice #INV-2026-904 from billing@acme.dev for $1,450.00 "
        "approved by ops@acme.dev. Portal: https://billing.acme.dev/invoices/904"
    )
    sample_logs = (
        "2026-11-18T10:15:00Z INFO Worker booted https://status.acme.dev/health\n"
        "2026-11-18T10:15:02Z WARN Retrying webhook to alerts@acme.dev\n"
        "2026-11-18T10:15:05Z ERROR Payment sync failed for Invoice #812 ($299.00)\n"
        "2026-11-18T10:15:09Z CRITICAL Circuit breaker opened\n"
    )

    with gr.Blocks(title="Structured JSON Extractor (ZeroGPU Ready)") as demo:
        gr.Markdown(
            "# 🧩 Structured JSON Extractor (`v0.2.0`)\n"
            "Deterministic invoice & log extraction with source-span evidence, replay hashes, "
            "and explicit JSON Schema validation. Runs fast on CPU basic and supports `@spaces.GPU`."
        )
        with gr.Row():
            raw_input = gr.Textbox(
                lines=8,
                label="Unstructured Invoice / Log / Ticket (synthetic/redacted text)",
                value=sample_invoice,
            )
            schema_input = gr.Code(
                language="json",
                label="Target JSON Schema (validated before output)",
                value=default_schema_str,
            )
        run_btn = gr.Button("Extract & Validate JSON", variant="primary")
        with gr.Row():
            out_data = gr.Code(language="json", label="Extracted Data")
            out_val = gr.Code(language="json", label="Schema Validation & Warnings")
        out_evidence = gr.Code(language="json", label="Source-Span Evidence & Replay Metadata")

        gr.Examples(
            examples=[
                [sample_invoice, default_schema_str],
                [sample_logs, default_schema_str],
            ],
            inputs=[raw_input, schema_input],
        )

        run_btn.click(
            fn=_extract_for_ui,
            inputs=[raw_input, schema_input],
            outputs=[out_data, out_val, out_evidence],
        )
    return demo


if __name__ == "__main__":
    create_demo().launch()
