# Security Policy

## Reporting a Vulnerability

Please report suspected vulnerabilities privately through the
[GitHub Security Advisories form](https://github.com/andrejpimenov122-lab/structured-json-extractor-space/security/advisories/new)
once it is available. Until then, or if you cannot access the form, email
[`andreyy.2200223@gmail.com`](mailto:andreyy.2200223@gmail.com). The GitHub
repository is planned for publication after the owner pushes it. The
repository and advisory form returned HTTP 404 on 2026-11-22.

Include the affected version and component, a minimal synthetic or redacted
example, expected and observed behavior, and the security impact. Keep
credentials, personal data, and customer records out of reports and public issues.

We aim to acknowledge reports within 72 hours of receipt and target coordinated
disclosure within 14 days of receipt.

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 0.3.x   | Yes       |
| < 0.3   | No        |

The local package metadata declares version 0.3.0 under the MIT license. The
public project page is the [Hugging Face Space](https://huggingface.co/spaces/snsnshnwh/structured-json-extractor).
Publication on [PyPI](https://pypi.org/project/structured-json-extractor/)
is not verified as of 2026-11-22. The project page returned a client challenge
and the [package metadata endpoint](https://pypi.org/pypi/structured-json-extractor/json)
returned HTTP 404.

## Scope

- `app.py` covers the Gradio entry point, deterministic text extraction,
  source-span evidence, replay metadata, and the app's schema subset validator.
- `json_extractor_ext/` covers the package entry point and the schema and
  payload modules `json_repair.py`, `schema_validator_ext.py`,
  `pii_redactor.py`, `openapi_converter.py`, and `dataclass_codegen.py`,
  plus `confidence_scorer.py` and `jsonl_stream_processor.py`.
- Local reports also cover `schema_inferencer.py` and `jcs_canonicalizer.py`,
  which the changelog lists in the unreleased 0.4.0 candidate inventory.

## Threat Model

- Treat pasted invoice, ticket, and log text, model output, JSONL records,
  and supplied schemas as untrusted. Report validation bypasses, repairs or
  conversions that change security-relevant data or constraints, misleading
  source spans, and inputs that exhaust processing resources.
- Treat generated Python source as untrusted when the schema comes from an
  untrusted source. Review it before importing or executing it.
- Use synthetic or redacted samples on the public Space. Extraction evidence
  can expose source text, and JSONL dead letters retain original lines.
  PII masking is reversible and covers specific patterns. Keep the mapping
  private because it contains the original values.

## Security Practices

- The Python 3.11+ base package declares zero runtime dependencies. Setuptools
  is a build dependency. Gradio is optional for the package, and the local
  Space requirements list Gradio and `spaces`.
- The schema engine resolves references locally in memory without network or
  disk I/O. JSON repair returns the list of applied transformations.
- The app returns replay hashes for input and schema. The JSONL processor uses
  SHA-256 for deduplication. The local canonicalizer computes SHA-256 over
  deterministic UTF-8 JSON. These are unkeyed hashes.
- Lockfile verification and project telemetry are not documented. Telemetry
  behavior of Gradio and the hosted Space is not verified.

## Coordinated Disclosure and Credit

We will coordinate publication timing with the reporter and discuss a revised
date if a fix needs more time. Public advisories will credit the reporter
with their consent. Reporters may request anonymity.
