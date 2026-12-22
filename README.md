# Hermes PLE Engine

A PLEBench submission harness based on the Hermes Agent runtime.

## Migration target

- Hermes fork: https://github.com/Hemansh2633B/hermes-agent
- Hermes branch: `ple/v1.0.8`
- Pinned Hermes commit: `a6a705983d77be85fa50121eb5f7768f4f6c321d`
- Benchmark: https://github.com/google-research/ple

This repository began from Google's official `sample_submissions/hermes-opus` adapter. The adapter has been ported from its original Hermes v0.22.2 pin to the exact Hermes v1.0.8 commit above.

## System architecture

For each PLE task, `serve.py` receives the evaluator's WebSocket task session. `taskbridge.py` provides the task protocol (WebSocket server), one `Session` per task, a local HTTP `Relay` giving subprocess agents access to the task container, and an `MCPClient` for the task's MCP servers.

The Hermes `task_env` terminal plugin (`task_env/`) routes shell and file operations into the isolated task container through the local relay. Hermes file tools use the configured terminal backend, so their filesystem operations target the same task container as shell commands. Task-provided MCP servers are exposed through the relay's `/mcp/<name>/` proxy endpoint.

Per-task isolation: each task runs Hermes with a fresh `HERMES_HOME` (a `tempfile.TemporaryDirectory`), a fresh terminal session, and a fresh taskbridge `Session`. Persistent user memory is disabled between independent benchmark tasks.

## Hermes version and commit

Hermes is pinned to commit `a6a705983d77be85fa50121eb5f7768f4f6c321d` on the `ple/v1.0.8` branch of the `Hemansh2633B/hermes-agent` fork. The install in `submission.yaml` clones that branch and fails unless `git rev-parse HEAD` equals the pinned commit. Dependencies are resolved from the pinned `uv.lock` via `uv sync --locked`.

## Installation

The harness is installed by the competition server per `submission.yaml`:

```yaml
install: >-
  git clone --depth 1 --branch ple/v1.0.8
  https://github.com/Hemansh2633B/hermes-agent /opt/harness/hermes
  && test "$(git -C /opt/harness/hermes rev-parse HEAD)" = a6a705983d77be85fa50121eb5f7768f4f6c321d
  && rm -rf /opt/harness/hermes/.git /opt/harness/hermes/tests /opt/harness/hermes/website
  && cd /opt/harness/hermes
  && UV_PROJECT_ENVIRONMENT=/opt/harness/venv UV_COMPILE_BYTECODE=1
  uv sync --locked --no-dev --extra anthropic --extra mcp --python 3.14
  && /opt/harness/venv/bin/python {src}/thinking_patch.py /opt/harness/hermes
  && /opt/harness/venv/bin/python -m compileall -q -j 0 /opt/harness/hermes
serve: /opt/harness/venv/bin/python {src}/serve.py
```

Key points:
- The install fails if the cloned commit differs from `a6a7059...` (reproducible pin).
- `--locked` keeps dependencies reproducible via `uv.lock`.
- `thinking_patch.py` applies the install-time thinking-policy patch and fails loudly if its anchor is absent (guards against silent drift on Hermes upgrades).
- `task_env/` is copied into the Hermes home as the `task_env` plugin.

## PLE adapter workflow

1. The evaluator opens a WebSocket and sends a `task` message (`instruction`, `workdir`, `limits.agent_timeout_sec`, `mcp_servers`).
2. `taskbridge.run(solve)` listens on `$PORT` and creates one `Session` per task.
3. `serve.solve()` builds a Hermes `config.yaml` (model provider, terminal backend `task`, MCP servers routed through the local relay, compression, memory disabled), writes the task instruction to `task.md`, and launches Hermes with `--yolo chat --query-file task.md --format stream-json ...`. For finite task deadlines it sets `agent.run_budget_seconds` in the config; Hermes v1.0.8's gateway one-shot rejects the otherwise-advertised `--run-budget` flag.
4. Hermes streams JSONL events; `serve.Events` collects text, tool events, the `result` event, and token usage.
5. On completion or cancellation, `taskbridge` sends `done` with the final message (never `error` when a summary exists), then cleanup stops the detached gateway only when its task-specific identity is verified. Ambiguous ownership retains the Hermes home rather than deleting files a live process may use; container teardown may provide the final cleanup boundary.

## Environment variables

Set by the evaluation container / `serve.py`:

- `MODEL_NAME` — the task's model identifier (required).
- `MODEL_API_KEY` — API key for the OpenAI-compatible endpoint.
- `MODEL_BASE_URL` — base URL for OpenAI-compatible (non-Claude) models.
- `ANTHROPIC_BASE_URL` — when set, routes Claude through the Anthropic provider; the same URL is used for context-compression summary calls and as `HERMES_NATIVE_THINKING_BASE_URL`.
- `HERMES_NATIVE_THINKING_BASE_URL` — endpoint whose signed Claude thinking blocks are preserved (set to `ANTHROPIC_BASE_URL` for Claude via the gateway).
- `TASK_RELAY_URL` — local HTTP relay URL (set by `taskbridge.Relay.env()`); commands run in the task container, never the harness host.
- `TASK_WORKDIR` / `TERMINAL_CWD` — task working directory.
- `REASONING_EFFORT` — overrides the model-specific reasoning level.
- `HERMES_HOME` — isolated per-task temporary directory.

Never commit API credentials; `.env` is secrets only.

## Local testing

A Python venv with `websockets` and `pyyaml` is sufficient for the harness's own tests:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install websockets==15.0.1 pyyaml python-dotenv
```

Run the automated compatibility tests (no model API calls; includes local subprocess lifecycle tests):

```bash
cd hermes-ple-engine
python3 -m unittest discover -s tests
```

Syntax check all files:

```bash
python3 -m compileall .
```

Verify the Hermes pin in `submission.yaml`:

```bash
python3 -m unittest tests.test_config -v
```

## Evaluation commands

From the official PLE benchmark repository (`ple-benchmark/`), with its documented environment:

```bash
uv run python -m kit validate ../hermes-ple-engine
uv run python -m kit check ../hermes-ple-engine
```

`kit validate` checks `submission.yaml` without Docker. `kit check` builds and smoke-tests the entry as the server does and requires `MODEL_PROXY_URL`/`MODEL_PROXY_KEY` for the `google-cloud` model smoke test (see `kit/model_proxy/`). Do not launch the full 29-task evaluation (`uv run python eval/run.py ../hermes-ple-engine`) until `kit check` passes.

## Known limitations

- Phase 6 passed compilation, 61 unit/local-process tests, and structural `kit validate`. Phase 6.5 scripted runtime acceptance passed in two hosted runs with the exact locked Hermes install, `kit validate`, `kit check`, first deterministic model request, all t1–t10 assertions, and teardown checks. This is protocol/runtime proof, not a real-model benchmark. The 29-task evaluation remains unrun because local Docker/uv, model/judge proxy, and Hugging Face dataset access are unavailable. See [`docs/validation/phase6-report.md`](docs/validation/phase6-report.md) and [`docs/validation/phase6.5-runtime-acceptance.md`](docs/validation/phase6.5-runtime-acceptance.md).
- The official 29-task evaluation has not been run; it requires the competition's model proxy credentials and Docker-based evaluation server.
- `_ThreadedProcessHandle` is an underscored Hermes internal. It is used via the current v1.0.8 module path (`terminal_backends.environment_output`) to preserve streaming, cancellation, and process-lifecycle semantics. Compatibility tests cover its `poll`/`kill`/`wait`/`stdout`/`returncode` contract.
- The install-time `thinking_patch.py` patches Hermes core (`agent/anthropic_thinking_policy.py`). It is idempotent and raises `SystemExit` if its anchor is not found exactly once, so a future Hermes upgrade cannot silently skip it.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `kit validate` fails on `submission.yaml` | `model_api` or commit pin mismatch | Confirm `model_api` and the pinned commit match `a6a7059...` |
| `kit check` fails on `MODEL_PROXY_URL`/`MODEL_PROXY_KEY` | Model proxy credentials not set | Export them or use `--env-file`; see `kit/model_proxy/` |
| `hermes chat` crashes on Claude task | `summary_route` missing `MODEL_BASE_URL` | `serve.py` now falls back to `ANTHROPIC_BASE_URL` for Claude compression |
| Commands run on harness host instead of task container | `TASK_RELAY_URL` not set | `serve.py` sets `TASK_RELAY_URL` from `taskbridge.Relay.env()` |
| Malformed stream JSON crashes the harness | `serve.Events.on_line` | Malformed lines are skipped; non-dict events ignored |
| No final answer on cancelled task | `Events.tail` / `session.final_message` | Last accumulated text is preserved as `final_message` |

## Licensing

The PLE adapter files retain their original Google LLC Apache 2.0 notices. Hermes Agent is distributed separately under its upstream MIT license. Consult each repository's license for its terms.

## Security

- Never commit API credentials.
- Never bypass competition restrictions.
- Never expose evaluator secrets.
- Never weaken task-container isolation: all commands and file operations route through `TASK_RELAY_URL` into the task container; the harness host never executes task commands.
