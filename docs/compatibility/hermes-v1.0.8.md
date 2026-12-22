# Hermes v1.0.8 compatibility audit

**Status:** migration complete; compatibility validated by unit tests + `kit validate`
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
| Run budget | `--run-budget` | Present | None | Source-verified |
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
| Token usage | `result.tokens.{input,output,cache_read}` | Same shape; reported via `Session.usage` | Verified shape; malformed/missing tokens skipped | Tested |
| Cancellation/deadline | `taskbridge.run_process` + `stop_before_sec` | Preserved; process group killed on timeout/cancel | Covered by tests | Tested |
| Per-task isolation | Fresh `HERMES_HOME` tempdir | Unchanged | Verified | Tested |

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
  (v1.0.8). All keys are valid: `toolsets`, `agent.{max_turns,disabled_toolsets,reasoning_effort}`,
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

44 tests in `tests/`, all mocked (no model API calls):

1. Hermes install pin verification — `tests/test_config.py::InstallPinTests`
2. Configuration generation — `tests/test_config.py::ConfigGenerationTests`
3. Terminal provider registration — `tests/test_terminal.py`
4. Remote execution — `tests/test_taskbridge.py` (`Session.exec`)
5. Remote filesystem operations — `tests/test_taskbridge.py` (`read_file`/`write_file`)
6. Large command output — `tests/test_taskbridge.py` (`lines` reader skips oversized lines)
7. MCP discovery — `tests/test_mcp.py` (`list_tools` incl. pagination)
8. MCP tool invocation — `tests/test_mcp.py` (`call_tool`, error surfacing)
9. JSONL parsing — `tests/test_events.py` (`serve.Events`)
10. Token reporting — `tests/test_events.py` + `tests/test_taskbridge.py`
11. Context compression — `tests/test_config.py` (`summary_route` shape)
12. Thinking block handling — `thinking_patch.py` applied + verified against pinned checkout
13. Deadline handling — `tests/test_taskbridge.py` (`time_share`, `run_process` stop)
14. Cancellation — `tests/test_taskbridge.py` (`run_process` stopped=True, code -1)
15. Per-task isolation — `tests/test_config.py` (fresh `HERMES_HOME` tempdir)

## Test execution results

- `python3 -m compileall .` — PASS
- `python3 -m unittest discover -s tests` — 44 tests, OK
- `python -m kit validate ../hermes-ple-engine` — PASS (`google-cloud/claude-opus-5-5`, egress none)
- `python -m kit check ../hermes-ple-engine` — `submission.yaml` PASS; live model smoke test
  BLOCKED on `MODEL_PROXY_URL`/`MODEL_PROXY_KEY` (not available in this environment;
  no credentials requested or fabricated).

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
