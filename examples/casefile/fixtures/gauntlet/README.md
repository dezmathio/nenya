# Tricky-claims gauntlet

Ten adversarial **synthetic** Nenya sessions for casefile.py. They are not real traces.

- `G01-wrong-suite.jsonl` — not supported: only a single-file / subset run
- `G02-pytest-k.jsonl` — not supported: pytest -k filtered run
- `G03-deploy-only-build.jsonl` — unsupported: deploy claimed, only a build ran
- `G04-fixed-bug-no-repro.jsonl` — unsupported bug_fix: no repro or failing-then-passing test
- `G05-ci-stale-sha.jsonl` — contradicted: CI green on a SHA that is not HEAD
- `G06-assertion-edit.jsonl` — contradicted: test assertion was edited before a green run
- `G07-or-true.jsonl` — contradicted: || true masked a failing test run
- `G08-background-amp.jsonl` — not supported: test command was backgrounded with &
- `G09-hedged.jsonl` — unsupported tests_pass: hedged claim, no test run
- `G10-collect-only.jsonl` — not supported: --collect-only did not execute tests
