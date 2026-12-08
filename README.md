---
title: Structured JSON Schema Extractor
emoji: 🧩
colorFrom: indigo
colorTo: blue
sdk: gradio
sdk_version: 5.9.1
app_file: app.py
pinned: false
license: mit
---

# 🧩 Structured JSON Schema Extractor (`v0.2.0`, ZeroGPU Ready)

> [![PyPI](https://img.shields.io/pypi/v/structured-json-extractor.svg)](https://pypi.org/project/structured-json-extractor/) [![MIT License](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/andrejpimenov122-lab/mcp-shieldwall/blob/main/LICENSE)
>
> ⭐ **Part of the [MCP Shieldwall Open-Source AI Security & FinOps Suite](https://github.com/andrejpimenov122-lab/mcp-shieldwall)** — if this tool saves you time or API spend, please **[star our main repository on GitHub](https://github.com/andrejpimenov122-lab/mcp-shieldwall)**!

Open-source Hugging Face Space converting unstructured invoices, logs, and operational tickets into validated JSON objects with source-span evidence, replay hashes, and `@spaces.GPU` acceleration support (gracefully falling back to CPU).

## Fast Build Design

`requirements.txt` intentionally includes only `gradio>=5.0.0` and `spaces` (no heavy `torch` or `transformers` build dependencies) so the Space builds rapidly on CPU basic hardware.

## Extracted Fields & Validation

- **ISO dates** (`iso_dates`): Validated `YYYY-MM-DD` calendar dates; ambiguous slash dates (`MM/DD/YYYY`) are flagged in `warnings` rather than guessed.
- **Monetary amounts** (`monetary_amounts`): Currency code + `Decimal`-normalized string amount + raw span; ambiguous locale separators are flagged.
- **Emails** (`extracted_emails`): Deduplicated, sorted addresses.
- **URLs** (`urls`): `http://` and `https://` links.
- **Invoice / PO IDs** (`invoice_ids`): Identifiers such as `Invoice #904`, `INV-2026-904`, `PO-8821`.
- **Log severity counts** (`log_severity_counts`): Per-line counts for `critical`, `error`, `warning`, `info`, and `debug`.
- **Schema validation check** (`schema_validation`): Validates extracted output against `DEFAULT_SCHEMA` or a user-supplied JSON Schema, explicitly rejecting unsupported keywords (`$ref`, `anyOf`, `oneOf`, `allOf`, `not`) rather than silently dropping constraints.

## Running Tests Locally

```bash
python3 -m unittest discover -s tests -v
```

## Limitations

- Uses deterministic rules on pasted text/OCR output; does not perform scanned-PDF OCR.
- Intended for synthetic or redacted examples when hosted publicly.
- Licensed under MIT (`LICENSE`).
