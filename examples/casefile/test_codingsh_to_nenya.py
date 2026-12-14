#!/usr/bin/env python3
"""Tests for the docs-based coding.sh importer. No real coding.sh session required."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from codingsh_to_nenya import UNTESTED_NOTE, convert_file, load_events


HERE = Path(__file__).resolve().parent
JSONL = HERE / "fixtures" / "codingsh" / "session_synthetic.jsonl"
WRAPPED = HERE / "fixtures" / "codingsh" / "session_synthetic.json"


class CodingShImporterTests(unittest.TestCase):
    def test_fixture_event_fields(self):
        evs, session = load_events(JSONL)
        self.assertIsNone(session)
        self.assertGreaterEqual(len(evs), 10)
        first = evs[0]
        for key in ("id", "v", "sessionId", "ts", "agent", "kind", "payload"):
            self.assertIn(key, first)
        self.assertEqual(first["v"], 0)
        self.assertIsInstance(first["ts"], int)
        kinds = {e["kind"] for e in evs}
        for k in ("session.start", "user.message", "tool.start", "tool.end", "file.change", "test.result", "assistant.message", "session.end"):
            self.assertIn(k, kinds)

    def test_jsonl_and_wrapped_session_convert(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "from-jsonl.jsonl"
            info = convert_file(JSONL, out)
            self.assertEqual(info["note"], UNTESTED_NOTE)
            evs = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
            self.assertEqual((evs[0].get("attrs") or {}).get("nenya.adapter_note"), UNTESTED_NOTE)
            self.assertEqual((evs[0].get("attrs") or {}).get("cursor.source_kind"), "codingsh-trace-v0")
            self.assertEqual(evs[0].get("schema_version"), "0.1")
            self.assertTrue(any((e.get("attrs") or {}).get("user.message") for e in evs))
            self.assertTrue(any("all tests pass" in str((e.get("attrs") or {}).get("assistant.message") or "").lower() for e in evs))
            self.assertTrue(
                any(
                    (e.get("attrs") or {}).get("command") == "pytest -q"
                    and (e.get("attrs") or {}).get("exit_code") == 1
                    for e in evs
                    if e.get("kind") == "tool_call" and e.get("phase") == "end"
                )
            )
            self.assertTrue(
                any(
                    (e.get("attrs") or {}).get("command") == "pytest -q"
                    and (e.get("attrs") or {}).get("exit_code") == 0
                    for e in evs
                    if e.get("kind") == "tool_call" and e.get("phase") == "end"
                )
            )
            self.assertTrue(
                any(
                    (e.get("attrs") or {}).get("path") == "add.py" or (e.get("attrs") or {}).get("fs.path") == "add.py"
                    for e in evs
                )
            )
            self.assertTrue(
                any((e.get("attrs") or {}).get("codingsh.kind") == "test.result" and (e.get("attrs") or {}).get("exit_code") == 0 for e in evs)
            )

            out2 = Path(tmp) / "from-wrapped.jsonl"
            info2 = convert_file(WRAPPED, out2)
            evs2 = [json.loads(l) for l in out2.read_text().splitlines() if l.strip()]
            self.assertEqual(info["session_id"], info2["session_id"])
            u1 = [(e.get("attrs") or {}).get("user.message") for e in evs if (e.get("attrs") or {}).get("user.message")]
            u2 = [(e.get("attrs") or {}).get("user.message") for e in evs2 if (e.get("attrs") or {}).get("user.message")]
            self.assertEqual(u1, u2)


if __name__ == "__main__":
    unittest.main()
