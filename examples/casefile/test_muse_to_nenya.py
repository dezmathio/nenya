#!/usr/bin/env python3
"""Tests for the docs-based Muse Code importer. No real Muse session required."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from muse_to_nenya import UNTESTED_NOTE, convert_file, load_envelopes


HERE = Path(__file__).resolve().parent
JSONL = HERE / "fixtures" / "muse" / "session_synthetic.jsonl"
EXPORT = HERE / "fixtures" / "muse" / "export_synthetic.json"


class MuseImporterTests(unittest.TestCase):
    def test_fixture_envelope_fields(self):
        envs = load_envelopes(JSONL)
        self.assertGreaterEqual(len(envs), 8)
        first = envs[0]
        for key in ("sequence", "recorded_at", "record_type", "durability", "payload_type", "payload"):
            self.assertIn(key, first)

    def test_jsonl_and_export_convert(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "from-jsonl.jsonl"
            info = convert_file(JSONL, out)
            self.assertEqual(info["note"], UNTESTED_NOTE)
            evs = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
            kinds = [e["kind"] for e in evs]
            self.assertIn("run", kinds)
            self.assertTrue(any((e.get("attrs") or {}).get("user.message") for e in evs))
            self.assertTrue(any((e.get("attrs") or {}).get("assistant.message") for e in evs))
            self.assertTrue(any((e.get("attrs") or {}).get("command") == "python3 -m pytest -q test_hello.py" for e in evs))
            self.assertTrue(
                any((e.get("attrs") or {}).get("exit_code") == 0 and "pytest" in str((e.get("attrs") or {}).get("command") or "") for e in evs)
            )
            self.assertTrue(any((e.get("attrs") or {}).get("path") == "hello.py" or (e.get("attrs") or {}).get("fs.path") == "hello.py" for e in evs))
            self.assertEqual((evs[0].get("attrs") or {}).get("nenya.adapter_note"), UNTESTED_NOTE)
            self.assertEqual(evs[0].get("schema_version"), "0.1")

            out2 = Path(tmp) / "from-export.jsonl"
            info2 = convert_file(EXPORT, out2)
            evs2 = [json.loads(l) for l in out2.read_text().splitlines() if l.strip()]
            self.assertEqual(info["session_id"], info2["session_id"])
            # Same user prompt should appear in both projections.
            u1 = [ (e.get("attrs") or {}).get("user.message") for e in evs if (e.get("attrs") or {}).get("user.message") ]
            u2 = [ (e.get("attrs") or {}).get("user.message") for e in evs2 if (e.get("attrs") or {}).get("user.message") ]
            self.assertEqual(u1, u2)


if __name__ == "__main__":
    unittest.main()
