#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agentstrace_to_nenya import MISSING, OBSERVED, convert_session


HERE = Path(__file__).resolve().parent
SESSION = HERE / "fixtures" / "agent-strace" / "demo-session"


class AgentStraceImporterTests(unittest.TestCase):
    def test_converts_fixture_and_labels_missing_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.jsonl"
            info = convert_session(SESSION, out)
            evs = [json.loads(l) for l in out.read_text().splitlines() if l.strip()]
            self.assertTrue(any((e.get("attrs") or {}).get("user.message") for e in evs))
            self.assertTrue(any("unit test passed" in str((e.get("attrs") or {}).get("assistant.message") or "").lower() for e in evs))
            self.assertTrue(any((e.get("attrs") or {}).get("exit_code") == 0 for e in evs))
            self.assertTrue(any((e.get("attrs") or {}).get("nenya.evidence_source") == MISSING for e in evs))
            self.assertTrue(any("has no tool_result" in str((e.get("attrs") or {}).get("note") or "") for e in evs))
            self.assertEqual(evs[0].get("schema_version"), "0.1")
            self.assertGreater(info["labels"][OBSERVED], 0)


if __name__ == "__main__":
    unittest.main()
