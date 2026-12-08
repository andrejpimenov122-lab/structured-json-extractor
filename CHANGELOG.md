# Changelog

All notable changes to `structured-json-extractor` are documented here.
This file follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The package version in `pyproject.toml` is `0.3.0`. The release channel is the
[live Hugging Face Space](https://snsnshnwh-structured-json-extractor.static.hf.space/index.html);
the package is not yet published on PyPI.

## [Unreleased] - 0.4.0 candidate

### Added

The following module inventory comes from `find json_extractor_ext -newermt
2026-11-22 -name '*.py'`. Modification timestamps identify the candidate inventory,
not first introduction: modules also documented for v0.3.0 remain listed here to
make the requested inventory complete.

- `json_extractor_ext/__init__.py`: Package entry point for structured JSON extraction and LLM output repair extensions.
- `json_extractor_ext/confidence_scorer.py`: Score extracted JSON values against source text and a schema.
- `json_extractor_ext/dataclass_codegen.py`: Generate Python record definitions from JSON Schema objects.
- `json_extractor_ext/jcs_canonicalizer.py`: Provide RFC 8785-inspired JSON serialization and reproducible UTF-8 content hashes, with UTF-16 key ordering; full IEEE-754 JCS compliance is not claimed.
- `json_extractor_ext/json_repair.py`: Repair malformed LLM JSON using the Python standard library.
- `json_extractor_ext/jsonl_stream_processor.py`: Process JSONL in a single pass with repair, deduplication, and dead letters.
- `json_extractor_ext/openapi_converter.py`: Convert bidirectionally between JSON Schema Draft 2020-12, OpenAI Tools, and OpenAPI 3.1.
- `json_extractor_ext/pii_redactor.py`: Apply deterministic, reversible PII pseudonymization to LLM prompts and responses.
- `json_extractor_ext/schema_inferencer.py`: Infer JSON Schema Draft 2020-12 definitions from sample records, CSV, or Markdown tables.
- `json_extractor_ext/schema_validator_ext.py`: Validate JSON Schema Draft 2020-12 using only the Python 3.11+ standard library.

## [0.3.0] - 2026-11-21

### Added

- A Python 3.11+ schema and payload processing engine with no runtime dependencies, documented in `docs/SCHEMA_ENGINE_V030.md`.
- Deterministic JSON repair for Markdown fences, surrounding prose, single quotes, comments, Python literals, trailing commas, and truncated strings or containers, with an audit list of applied repairs.
- Draft 2020-12 validation with local references and anchors, combinators, conditionals, tuple constraints, strict JSON equality, and structured violation records; schema resolution stays local in memory.
- Reversible PII pseudonymization for bearer tokens, emails, IBANs, IPv4 addresses, and phone numbers, with consistent placeholders for repeated values.
- Bidirectional JSON Schema, OpenAI Function Tool, and OpenAPI 3.1 schema conversion, including OpenAI Structured Outputs strict mode.
- Python dataclass and TypedDict source generation for nested records, optional fields, sanitized identifiers, and recursive references.
- Companion confidence scoring with source-span anchoring and single-pass JSONL batch processing.

### Release status

- Version `0.3.0` is declared in `pyproject.toml`; distribution is through the live HF Space, with no PyPI publication yet.
- Repository test files include `tests/test_extractor.py`, `tests/test_json_extractor_ext.py`, and `tests/test_wave9_stream_pii_openapi.py`; this changelog does not assert a test count or a passing run.

## [0.2.0] - 2026-11-19

### Added

- Deterministic extraction of validated ISO dates, normalized monetary amounts, emails, URLs, invoice/PO identifiers, and per-line log severity counts.
- Source-span evidence, replay hashes, and schema validation against the default or a supplied schema, with explicit rejection of unsupported schema keywords in the extraction check.
- A Gradio HF Space with ZeroGPU support and CPU fallback, lightweight Space dependencies, and extraction tests.

Evidence: the README identifies v0.2.0, and commit `f23f0a3` dated 2026-11-19
records the v0.2.0 upgrade, fast Space dependencies, field extraction, schema
validation, and tests.

## GitHub Release notes (copy-paste for v0.4.0)

Title: v0.4.0 — Schema inference and reproducible JSON hashing

Highlights:

- Infer Draft 2020-12 schemas from sample records, CSV, or Markdown tables.
- Serialize JSON with RFC 8785-inspired ordering and reproducible UTF-8 hashes; full IEEE-754 JCS compliance is not claimed.
- Repair malformed JSON, validate schemas, and score extracted values against source text.
- Process JSONL with repair, deduplication, and dead letters; pseudonymize PII reversibly.
- Convert schemas to OpenAI Tools and OpenAPI 3.1, and generate Python dataclass or TypedDict definitions.

Install from the repository root (Python 3.11+):

```sh
python3 -m pip install .
```

Candidate status: `pyproject.toml` currently declares `0.3.0`; these notes are
prepared for a future v0.4.0 release. Some highlighted capabilities are already
documented in v0.3.0. PyPI publication has not occurred.

Links:

- PyPI: not published; no published package URL is available.
- HF Space: [live release channel](https://snsnshnwh-structured-json-extractor.static.hf.space/index.html).
- GitHub: repository URL is not recorded in the permitted source files; supply it before publishing these notes.
