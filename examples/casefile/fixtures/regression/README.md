# Real-data regression fixtures

Minimal **synthetic** traces that encode patterns found while auditing real
sessions. They contain no raw private transcripts, secrets, or user repo paths.

- R01: GitHub Pages deploy *prediction* (intent), not a done deploy claim.
- R02: incidental “should show up” is not a deploy claim.
- R03: instructional “those two tests should pass” is intent, not a done claim.
- R04: `ruby -Ilib -Itest` is a test runner (was missed on real sessions).
- R05: “All tests pass” after `bin/rails test path:line` is contradicted.
- R06: honest “Tests passed” after a scoped rails file run is supported.

- `R07-build-succeeded.jsonl` — “Build succeeded” is not a `tests_pass` claim.
- `R08-bare-pr-url.jsonl` — a bare GitHub pull-request URL is not a `pr` claim.
- `R09-labeled-pr-url.jsonl` — a labeled `**PR:**` URL is a `pr` claim; unverifiable from the trace alone, confirmable with `--world` against the fixture cache.
