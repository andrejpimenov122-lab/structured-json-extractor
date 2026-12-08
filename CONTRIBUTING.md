# Contributing Guide

Thank you for contributing! Small, focused fixes, tests, and documentation improvements are welcome.

## Development setup

Use Python 3.11 or newer. From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
python3 -m pip install pytest
```

The core package has zero runtime dependencies; setuptools is a build dependency and pytest is a development dependency. To work with the optional Gradio UI dependency, use:

```bash
python3 -m pip install -e '.[gradio]'
```

## Tests and coding rules

Run the full suite from the repository root:

```bash
python3 -m pytest -q tests
```

For a focused run, for example:

```bash
python3 -m pytest -q tests/test_json_extractor_ext.py
```

- Keep the core standard-library-only and compatible with Python 3.11+.
- Preserve deterministic extracted values, ordering, source spans, repair logs, and hashes for identical inputs. Treat elapsed-time and throughput statistics separately from deterministic results.
- Every change ships with tests: add or update relevant coverage, including a regression case for a bug fix, and run the suite for documentation changes too.
- Keep imports and tests offline. Mock `urllib.request.urlopen` if exercising a network-facing path; never call a live service during tests.
- Prefer small functions, clear error messages, and synthetic or redacted fixtures. Keep secrets and real personal data out of code, examples, and reports.

## Commits and pull requests

1. Fork the repository and create a focused branch, such as `feat/my-improvement` or `fix/repair-edge-case`.
2. Make small commits with imperative subjects. Prefixes such as `fix:`, `test:`, and `docs:` are welcome; no special tooling is required.
3. Open a pull request describing the problem, the resulting behavior, any compatibility impact, and the test command and result. Link a related issue when available.
4. Keep unrelated cleanup out of the pull request. Discuss larger API or dependency changes with the maintainer first.

For contribution questions, open a regular issue or contact the maintainer at [andreyy.2200223@gmail.com](mailto:andreyy.2200223@gmail.com).

## Good first issue ideas

These are focused additions to existing modules, rather than requests to rebuild their current features. Check open issues before starting.

1. **Repair escape sequences:** In `json_extractor_ext/json_repair.py`, add table-driven regression tests combining escaped backslashes and quotes with comma/comment-like text inside strings. Assert both the recovered value and the exact repair log.
2. **Confidence offsets with Unicode:** In `json_extractor_ext/confidence_scorer.py`, test an emoji before an anchor and repeated non-ASCII text. Verify that the first match uses Python character offsets and slices back to the reported raw span.
3. **PII detector boundaries:** In `json_extractor_ext/pii_redactor.py`, add boundary tests for out-of-range IPv4 octets and date-shaped phone candidates. Check that rejected candidates remain unchanged and any accepted replacements restore exactly.
4. **Generated class-name collisions:** In `json_extractor_ext/dataclass_codegen.py`, test two nested object schemas with the same title for both dataclass and TypedDict output. Check unique class names and resolved field annotations.
5. **JSONL cancellation behavior:** In `json_extractor_ext/jsonl_stream_processor.py`, add tests where the extractor raises `KeyboardInterrupt` or `SystemExit`. Confirm propagation instead of conversion to a dead letter, and verify that later input is not consumed.

## Security reports

Follow [SECURITY.md](SECURITY.md) to report vulnerabilities privately. Email the maintainer at [andreyy.2200223@gmail.com](mailto:andreyy.2200223@gmail.com) if the advisory form is unavailable. Do not post sensitive details in public issues.
