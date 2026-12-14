# Sandbox egress (v1)

## Default: container-level block

`observe run` starts containers with **`docker run --network=none`**. No IP egress is possible from inside the container, independent of the Python `getaddrinfo` patch.

The reference agent still logs **`net`** events for explicit URL checks (`net_check` tool) and for in-process DNS attempts when the allowlist patch is enabled.

## Host allowlist (`--allow-hosts`)

| Layer | What it does today |
|-------|-------------------|
| Docker `--network=none` | Blocks all container egress (default). |
| `OBSERVE_ALLOW_HOSTS` | Passed into the agent for **trace semantics** and in-process checks; does **not** open Docker networking by itself. |
| Future `--network=restricted` | Planned: optional bridge + iptables/proxy so allowlisted hosts work without full egress. |

Documented path for operators who need real outbound to specific hosts:

1. Keep `--network=none` for maximum isolation (recommended for CI and untrusted tasks).
2. To allowlisted egress later: build/run with a restricted network profile (not shipped in M2) while still emitting `net` + `policy` events from the SDK.

## CI

End-to-end tests build `observe-sandbox:local` once (unless `OBSERVE_SKIP_BUILD=1`) and assert:

- JSONL validates
- Blocked `net` events appear in the trace
- Optional: `tests/test_docker_egress.py` proves `curl` fails under `--network=none`
