"""Unit tests for structured-json-extractor-space v0.2.0."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app


class TestStructuredExtractor(unittest.TestCase):
    def test_invoice_extraction_and_default_schema_validation(self) -> None:
        raw = (
            "2026-11-18 — Invoice #INV-2026-904 from billing@acme.dev for $1,450.00 "
            "approved by ops@acme.dev. Receipt: https://billing.acme.dev/invoices/904."
        )
        result = json.loads(app.extract_structured_fields(raw))
        data = result["data"]

        self.assertEqual(data["iso_dates"], ["2026-11-18"])
        self.assertEqual(data["extracted_emails"], ["billing@acme.dev", "ops@acme.dev"])
        self.assertEqual(data["urls"], ["https://billing.acme.dev/invoices/904"])
        self.assertEqual(data["invoice_ids"], ["INV-2026-904"])
        self.assertEqual(
            data["monetary_amounts"],
            [{"raw": "$1,450.00", "currency": "USD", "amount": "1450.00"}],
        )
        self.assertTrue(result["schema_validation"]["valid"])
        self.assertEqual(result["schema_validation"]["errors"], [])

        # Verify source-span offsets against raw input text
        for ev in result["evidence"]:
            self.assertEqual(raw[ev["start"]:ev["end"]], ev["raw"])

    def test_log_severity_counts_and_multiline_stack(self) -> None:
        logs = (
            "2026-11-18T10:00:00Z INFO Booting worker https://status.acme.dev/health\n"
            "2026-11-18T10:00:01Z DEBUG Config loaded\n"
            "2026-11-18T10:00:02Z WARN Retrying webhook to alerts@acme.dev\n"
            "2026-11-18T10:00:03Z ERROR Invoice #812 failed ($299.00)\n"
            "2026-11-18T10:00:04Z FATAL Shutting down\n"
        )
        payload = app.extract_structured_payload(logs)
        counts = payload["data"]["log_severity_counts"]
        self.assertEqual(counts, {
            "critical": 1,
            "error": 1,
            "warning": 1,
            "info": 1,
            "debug": 1,
        })
        self.assertEqual(payload["data"]["line_count"], 5)
        self.assertEqual(payload["data"]["invoice_ids"], ["812"])
        self.assertTrue(payload["schema_validation"]["valid"])

    def test_custom_schema_validation_errors_and_unsupported_keywords(self) -> None:
        raw = "2026-11-18 Invoice from billing@acme.dev"
        # "Invoice from ..." must NOT match "from" as an invoice ID
        payload_default = app.extract_structured_payload(raw)
        self.assertEqual(payload_default["data"]["invoice_ids"], [])

        # Custom schema requiring non-empty invoice_ids (minItems: 1) should fail validation
        strict_schema = json.dumps({
            "type": "object",
            "required": ["invoice_ids"],
            "properties": {
                "invoice_ids": {"type": "array", "minItems": 1}
            },
        })
        failed = app.extract_structured_payload(raw, schema_json=strict_schema)
        self.assertFalse(failed["schema_validation"]["valid"])
        self.assertTrue(any("minItems" in e for e in failed["schema_validation"]["errors"]))

        # Unsupported keyword like anyOf must be explicitly rejected
        unsupported_schema = json.dumps({
            "type": "object",
            "properties": {
                "iso_dates": {"anyOf": [{"type": "array"}, {"type": "null"}]}
            },
        })
        rejected = app.extract_structured_payload(raw, schema_json=unsupported_schema)
        self.assertFalse(rejected["schema_validation"]["valid"])
        self.assertIn("$.properties.iso_dates.anyOf", rejected["schema_validation"]["unsupported_keywords"])

    def test_ambiguous_dates_and_deterministic_replay_hashes(self) -> None:
        raw = "Due 03/04/2026 or 2026-99-99 for EUR 42.50 (PO-7741)."
        p1 = app.extract_structured_payload(raw)
        p2 = app.extract_structured_payload(raw)

        self.assertEqual(p1["data"]["iso_dates"], [])
        self.assertEqual(p1["data"]["invoice_ids"], ["PO-7741"])
        self.assertEqual(p1["data"]["monetary_amounts"][0]["currency"], "EUR")
        self.assertGreaterEqual(len(p1["warnings"]), 2)
        self.assertEqual(p1["replay_metadata"], p2["replay_metadata"])
        self.assertEqual(p1["data"], p2["data"])

    def test_requirements_txt_is_lightweight(self) -> None:
        req_path = Path(__file__).resolve().parent.parent / "requirements.txt"
        lines = [ln.strip() for ln in req_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(lines, ["gradio>=5.0.0", "spaces"])


if __name__ == "__main__":
    unittest.main()
