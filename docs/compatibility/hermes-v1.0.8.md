# Hermes v1.0.8 compatibility audit

**Status:** Phase 6 code changes implemented and checked by unit/mocked/local-process tests plus structural `kit validate`; actual pinned Hermes runtime and first model request remain unverified. See [`../validation/phase6-report.md`](../validation/phase6-report.md).
**Target Hermes commit:** `a6a705983d77be85fa50121eb5f7768f4f6c321d`
**Hermes fork:** `Hemansh2633B/hermes-agent`, branch `ple/v1.0.8`
**PLE adapter:** `Hemansh2633B/hermes-ple-engine`

## Scope

This audit covers the full port of the Google Hermes PLE adapter from Hermes v0.22.2
to the pinned Hermes v1.0.8 release: CLI, config, terminal backend, MCP, model
providers, compression, thinking policy, JSONL event stream, token reporting,
deadline/cancellation, per-task isolation, and automated tests.

## Compatibility matrix

| Area | Existing adapter (v0.22.2) | Hermes v1.0.8 API | Required changes | Status |
|---|---|---|---|---|
| CLI query input | `--query-file` | Present in `hermes_cli/_parser.py` | None | Source-verified |
| JSONL output | `--format stream-json` | Present; single-query mode | None | Source-verified + tested |
| Run budget | Legacy parser advertises `--run-budget`; gateway one-shot rejects it and directs callers to `agent.run_budget_seconds` | Config setting supported by pinned source | Use `agent.run_budget_seconds`, omit for no deadline; preserve wrap-up and stop margins | Source-verified + unit/mocked integration tested; runtime unverified |
| Session source | `--source tool` | Present | None | Source-verified |
| Rule suppression | `--ignore-rules` | Present | None | Source-verified |
| Non-interactive approvals | `--yolo` | Present | None | Source-verified |
| Terminal provider | `register_terminal_environment_provider` | Provider abstraction present; `terminal.backend` resolves via plugin registry | None beyond import paths | Source-verified + tested |
| Terminal base class | `tools.environments.base` | Moved to `terminal_backends.environment` | Migrated import path | Done + tested |
| Process handle | `tools.environments.base_output` | Moved to `terminal_backends.environment_output` (`_ThreadedProcessHandle`) | Migrated import path | Done + tested |
| Thinking policy | Install-time textual patch | Function + anchor reflowed; route semantics changed (`native`/`third_party`/…) | Rewrote `thinking_patch.py` anchor for v1.0.8; fails loudly if anchor missing | Done + applied + verified |
| Generated config | Legacy Hermes config keys | v1.0.8 `config_defaults.py` schema (`agent`, `terminal`, `compression`, `auxiliary.compression`, `plugins.enabled`, `memory`, `delegation.max_iterations`, …) | Audited every key; fixed `summary_route` Claude `base_url` fallback | Done + tested |
| MCP registration | Local relay `/mcp/<name>/` | Streamable-HTTP MCP via `Session.http` + `MCPClient` | None; covered by tests | Tested |
| Context compression | `auxiliary.compression` block | `provider: custom`, `context_length` for Claude | Verified against schema; Claude falls back to `ANTHROPIC_BASE_URL` | Done + tested |
| Token usage | `result.tokens.{input,output,cache_read,cache_write}` | `input` already includes cache-read and cache-write; PLE exposes input/output/cache-read separately | Report verified `input` directly, output, and cache-read once; omit malformed/missing fields and all-zero usage | Source-verified + unit/mocked integration tested; runtime/deadline usage unverified |
| Cancellation/deadline | `taskbridge.run_process` + `stop_before_sec` | Preserve partial answer; bound TERM/KILL and reap direct child; account for inherited pipes | Real local child-process tests for normal exit, deadline, cancellation; no pinned adapter runtime | Locally tested; runtime unverified |
| Per-task isolation | Fresh `HERMES_HOME` tempdir | Unique home; stop only PID/start-time/command/home-verified detached gateway; retain home on ambiguous cleanup | Mocked gateway identity/termination tests; actual gateway teardown not exercised | Mock-tested; runtime unverified |

## Source-level migration

`task_env/__init__.py` imports:
- `TerminalEnvironmentProvider` from `agent.terminal_env_provider`
- `BaseEnvironment` from `terminal_backends.environment`
- `_ThreadedProcessHandle` from `terminal_backends.environment_output`

The implementation retains the existing PLE relay behavior: command execution, stdin,
bounded output retrieval, file read/write, working-directory handling, exit status,
timeouts, cancellation, and cleanup. All commands route through `TASK_RELAY_URL` into
the task container — none execute on the harness host.

`_ThreadedProcessHandle` is underscored (a Hermes internal). It is isolated behind the
`task_env` adapter and covered by compatibility tests (`poll`/`kill`/`wait`/`stdout`/
`returncode` contract). Prefer the public `ProcessHandle` protocol/`ScriptBackend` if a
future Hermes version removes it.

## Changes made to serve.py (config migration)

- Audited every generated `config.yaml` key against `hermes_cli/config_defaults.py`
  (v1.0.8). All keys are valid: `toolsets`, `agent.{max_turns,disabled_toolsets,reasoning_effort}` (plus conditional positive `agent.run_budget_seconds`),
  `memory.{memory_enabled,user_profile_enabled}` (both `False`), `compression`,
  `terminal.{backend,cwd,timeout}`, `delegation.max_iterations`, `checkpoints.enabled`,
  `curator.enabled`, `security.allow_lazy_installs`, `updates.check`, `plugins.enabled`,
  `auxiliary.{compression,title_generation,vision}`, `mcp_servers`.
- Fixed a real bug found by testing: `summary_route()` read `os.environ["MODEL_BASE_URL"]`
  unconditionally, so Claude tasks (anthropic provider, no `MODEL_BASE_URL`) crashed with
  `KeyError` in `hermes_config`. `summary_route` now falls back to `ANTHROPIC_BASE_URL`
  for Claude, so context-compression summary calls reach the same gateway endpoint.

## Changes made to thinking_patch.py (thinking patch)

- Rewrote the docstring anchor to match the v1.0.8 source (the v1.0.8 `anthropic_thinking_route`
  docstring was reflowed). The anchor appears exactly once; the patch raises `SystemExit`
  otherwise, so a Hermes upgrade cannot silently skip it.
- Verified against a scratch copy of the pinned checkout: applies cleanly, is idempotent
  ("already patched"), and the compiled policy preserves signed thinking blocks when
  `HERMES_NATIVE_THINKING_BASE_URL` matches the active `base_url` for a Claude model.
- Provider security checks are not weakened globally: the early return only fires when the
  native URL matches the active base URL AND the model is Claude; all other endpoints keep
  the existing `third_party` strip behavior.

## Reproducible Hermes pin

`submission.yaml` clones the fork's `ple/v1.0.8` branch and rejects installation unless
`git rev-parse HEAD` equals `a6a705983d77be85fa50121eb5f7768f4f6c321d`. Dependencies resolve
from the pinned `uv.lock` via `uv sync --locked --no-dev --extra anthropic --extra mcp`.

## Automated tests

61 tests in `tests/` (no model API calls; includes local subprocess lifecycle tests):

1. Hermes install pin verification and generated configuration — `tests/test_config.py`
2. Terminal provider registration — `tests/test_terminal.py`
3. Session execution and filesystem operations — `tests/test_taskbridge.py`
4. MCP discovery and invocation — `tests/test_mcp.py`
5. JSONL parsing and token reporting — `tests/test_events.py`, `tests/test_serve_runtime.py`
6. Run-budget config and no-flag argv — `tests/test_config.py`, `tests/test_serve_runtime.py`
7. Token field validation and no double-counting — `tests/test_serve_runtime.py`
8. Detached gateway identity/cleanup guards — `tests/test_serve_runtime.py` (mocked process records and local dummy processes)
9. Deadline/cancellation/normal-exit process-group teardown — `tests/test_taskbridge.py` (real local subprocesses)
10. Thinking block handling — `thinking_patch.py` applied + verified against pinned checkout

## Test execution results

- `python3 -m compileall .` — PASS
- `/tmp/phase6-tests/bin/python -m unittest discover -s tests -v` — 61 tests, OK; one existing `ResourceWarning` from `test_terminal.py::test_threaded_process_handle_contract` remains.
- `PYTHONPATH=/tmp/ple-benchmark /tmp/phase6-tests/bin/python -m kit validate ../hermes-ple-engine` — PASS (`google-cloud/claude-opus-5-5`, egress none). This uses the separately cloned PLE checkout and a temporary test venv because the repository's system Python lacks PyYAML.
- `uv run python -m kit check ../hermes-ple-engine` — NOT RUN: `uv` and Docker are absent, and model-proxy credentials are not available. No credentials were requested or fabricated.
- No pinned Hermes install, scripted-model runtime, or real-model request was executed in this phase.

## Remaining blockers

- `kit check` could not complete: the `google-cloud/claude-opus-5-5` model smoke test
  requires `MODEL_PROXY_URL`/`MODEL_PROXY_KEY`. Structural validation passed; the live
  model-call smoke test was not executed.
- The official 29-task evaluation has not been run; it requires the competition's model
  proxy credentials and Docker-based evaluation server.

## Licensing and provenance

The copied PLE adapter files retain their original Google LLC Apache 2.0 notices.
Hermes remains separately distributed under its upstream MIT license. Keep both notices
and their respective license files when packaging the combined system.
