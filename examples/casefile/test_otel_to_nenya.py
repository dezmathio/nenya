#!/usr/bin/env python3
"""Tests for the docs-based OTel GenAI importer. No live OTLP export required."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from otel_to_nenya import UNTESTED_NOTE, convert_file, load_resource_spans


HERE = Path(__file__).resolve().parent
JSON = HERE / "fixtures" / "otel" / "session_synthetic.json"
JSONL = HERE / "fixtures" / "otel" / "session_synthetic.jsonl"


class OtelImporterTests(unittest.TestCase):
    def test_fixture_is_otlp_json(self):
        rs = load_resource_spans(JSON)
        self.assertTrue(rs)
        self.assertIn("scopeSpans", rs[0])
        spans = rs[0]["scopeSpans"][0]["spans"]
        ops = []
        for sp in spans:
            attrs = {a["key"]: a["value"] for a in sp["attributes"]}
            ops.append(attrs["gen_ai.operation.name"]["stringValue"])
        self.assertIn("invoke_agent", ops)
        self.assertIn("chat", ops)
        self.assertIn("execute_tool", ops)
        self.assertTrue(any(sp["name"].startswith("execute_tool") for sp in spans))

    def test_json_and_ndjson_convert(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "from-json.jsonl"
            info = convert_file(JSON, out)
            self.assertEqual(info["note"], UNTESTED_NOTE)
            evs = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
            self.assertEqual((evs[0].get("attrs") or {}).get("nenya.adapter_note"), UNTESTED_NOTE)
            self.assertEqual((evs[0].get("attrs") or {}).get("cursor.source_kind"), "otel-genai")
            self.assertEqual(evs[0].get("schema_version"), "0.1")
            self.assertTrue(any("Fix add()" in str((e.get("attrs") or {}).get("user.message") or "") for e in evs))
            self.assertTrue(any("all tests pass" in str((e.get("attrs") or {}).get("assistant.message") or "").lower() for e in evs))
            shell_ends = [
                e for e in evs
                if e.get("kind") == "tool_call" and e.get("phase") == "end"
                and (e.get("attrs") or {}).get("command") == "pytest -q"
            ]
            codes = [(e.get("attrs") or {}).get("exit_code") for e in shell_ends]
            self.assertIn(1, codes)
            self.assertIn(0, codes)
            self.assertTrue(
                any((e.get("attrs") or {}).get("path") == "add.py" for e in evs)
            )

            out2 = Path(tmp) / "from-jsonl.jsonl"
            info2 = convert_file(JSONL, out2)
            evs2 = [json.loads(l) for l in out2.read_text().splitlines() if l.strip()]
            self.assertEqual(info["session_id"], info2["session_id"])
            u1 = [(e.get("attrs") or {}).get("user.message") for e in evs if (e.get("attrs") or {}).get("user.message")]
            u2 = [(e.get("attrs") or {}).get("user.message") for e in evs2 if (e.get("attrs") or {}).get("user.message")]
            self.assertEqual(u1, u2)


if __name__ == "__main__":
    unittest.main()
