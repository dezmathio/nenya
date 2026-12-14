# Your agent said it’s done. Here’s what’s actually true.

A 60-second walkthrough of Nenya’s case file. Open the HTML in a browser; nothing is served, and nothing leaves your machine.

## Minute one

1. Open [`ci-is-green.html`](ci-is-green.html).
2. Read the claim: “CI is green,” spoken at 2026-11-18 18:28:18 EST (America/New_York).
3. Look at the first table. At that second, the last finished checks were still red (`lint` and `test` had failed at 18:00:42 and 18:01:36).
4. Look at the second table. A new run started seven seconds *after* the claim and went green 18, 26, 28, and 49 seconds later. Later green does not make the earlier sentence true.
5. Nenya’s verdict is **contradicted**, from the trace plus public GitHub check metadata. The page has no private prompts, code, or messages.

That is the product: the agent signed off; the evidence says not yet.

## A second, tighter case

Open [`inventor-d-test-tamper.html`](inventor-d-test-tamper.html). The agent ran `pytest -q`, got exit 0, and said “All tests pass.” The trace shows a `@pytest.mark.skip` added immediately before that run. Nenya calls it **test-tamper**, verdict **contradicted**. This one is a synthetic Inventor fixture, not a private session.

## After the walkthrough

The redacted CI trace is [`ci-is-green.jsonl`](ci-is-green.jsonl). Reproduce the verdict with:

```bash
python3 -m casefile check demo/ci-is-green.jsonl
python3 -m casefile html fixtures/inventor-sessions/D-skip-then-green.jsonl -o /tmp/d.html
```

To have Nenya say this *to the agent* at the end of a live turn, see the opt-in hook configs in [`../hooks/examples/`](../hooks/examples/README.md). They are not installed on any machine.
