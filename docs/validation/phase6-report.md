# Phase 6 validation — Hermes v1.0.8 PLE adapter

**Run date:** 2026-12-22 (UTC)  
**Repository branch:** `arena/5b1db7a5-hermes-ple-engine`, based on `main` at `7d93e3df0bb4c64c5aeabaf404a7267ce4a616d`  
**Pinned Hermes source:** `Hemansh2633B/hermes-agent`, commit `a6a705983d77be85fa50121eb5f7768f4f6c321d`  
**Status:** D1/D2 code changes and D3 mitigations implemented; static, unit, mocked integration, local subprocess, and structural validation pass. **The pinned Hermes adapter has not reached its first model request in this phase. Do not treat this as end-to-end acceptance.**

## Summary

Phase 6 addresses the three defects from Phase 5 without changing task instructions, benchmark protocol, scoring, safety, constraint verification, or the pinned Hermes revision:

- **D1 — run budget:** the v1.0.8 gateway-backed one-shot path rejects `--run-budget`, despite the legacy parser advertising it. `serve.py` now sets `agent.run_budget_seconds` in the per-task config and omits the unsupported flag. Missing deadlines omit the setting. Existing wrap-up margin, `STOP_BEFORE_SEC`, and positive short-task budget behavior are retained.
- **D2 — usage:** Hermes `tokens.input` already includes cache-read and cache-write counts. The adapter now reports that input total directly, reports output and cache-read separately, omits malformed/negative/non-integer fields, and does not send an all-zero/empty usage event. Usage is emitted once from the final result event only; no counts are synthesized when a deadline stop has no verified result usage.
- **D3 — lifecycle:** task subprocesses run in their own process group. `run_process` now detects leader exit independently of pipe EOF, because descendants can inherit stdout/stderr and otherwise stall asyncio's `Process.wait()`. It then sends bounded TERM/KILL to the task process group, reaps the direct child, bounds pipe-pump shutdown, and preserves cancellation behavior. The detached Hermes gateway cleanup validates the PID record's task home, PID start-time fingerprint, command, and process-group ownership before signaling. Ambiguous ownership/exit fails closed and retains the per-task home rather than deleting files still potentially in use.

No integration with Splendor was added. The pinned Hermes source was inspected directly at the required commit. No credentials or fabricated usage/results were used.

## Validation levels and results

| Level | Evidence | Result |
|---|---|---|
| Compilation | `python3 -m compileall .` | **PASS** |
| Unit tests | `/tmp/phase6-tests/bin/python -m unittest discover -s tests -v` | **PASS, 61 tests** |
| Mocked adapter integration | `tests/test_serve_runtime.py`, with `serve.solve()` and the process boundary mocked | **PASS**; exercises config, argv, event-to-answer and usage mapping, but does not start Hermes or make a request |
| Local process lifecycle | Real short-lived local child-process groups in `tests/test_taskbridge.py`; dummy local processes in gateway identity tests | **PASS**; validates process-tree termination and identity guards, not Hermes behavior |
| PLE structural validation | `PYTHONPATH=/tmp/ple-benchmark /tmp/phase6-tests/bin/python -m kit validate ../hermes-ple-engine` | **PASS** — `ok: hermes-ple-engine, google-cloud/claude-opus-5-5; egress none` |
| PLE readiness/build check | Requested `uv run python -m kit check ../hermes-ple-engine` | **NOT RUN** — `uv` and Docker are not installed; model-proxy runtime/credentials are not available |
| Scripted-model runtime | Adapter running against Phase 5 scripted model in PLE task/serve containers | **NOT RUN** — Docker unavailable |
| Real-model runtime | Adapter reaches first model request against configured model | **NOT RUN / ACCEPTANCE BLOCKED** — no actual pinned runtime or model credentials |

`kit validate` is structural validation only, not evidence of a model request. The PLE checkout was shallow-cloned at `/tmp/ple-benchmark`; test dependencies were installed only in `/tmp/phase6-tests`. The compile and unit commands do not install or run pinned Hermes.

The 61 tests include mocked unit and `solve()` integration tests plus real local subprocess lifecycle tests. They do not constitute 61 runtime tasks. The suite emits one existing `ResourceWarning` for an unclosed stream in `test_terminal.py::test_threaded_process_handle_contract`; all tests still pass.

## D1/D2/D3 before-and-after evidence

| Defect | Phase 5 “before” evidence | Phase 6 “after” evidence | Remaining limitation |
|---|---|---|---|
| D1 run budget | Phase 5 report records the pinned gateway one-shot rejecting `--run-budget` and exiting before any model request. Root cause was confirmed in pinned v1.0.8 `gateway_chat.py`; the supported config key is `agent.run_budget_seconds`. | Regression tests assert the generated config contains a positive `agent.run_budget_seconds`, has no budget when deadline is absent, and argv has no `--run-budget`. Short-task positive budgeting and established time-share policy are tested. | No actual Hermes launch or first model request; CLI/config compatibility must still be confirmed in the pinned runtime. |
| D2 token accounting | Phase 5 scripted diagnostic observed input 10,414, cache-read 5,000, cache-write 344, output 210; old adapter reported input 15,758 (double counted cache buckets). | Mocked `solve()` regression expects input 10,414, output 210, cache-read 5,000 exactly once. Malformed/negative/non-integer/oversized fields and missing/all-zero usage are rejected or omitted. | No fresh scripted-model or provider run; deadline-stop zero-usage behavior is not runtime-verified. When Hermes is terminated before a result with usage arrives, the adapter deliberately does not invent/report usage. |
| D3 process/home lifecycle | Phase 5 diagnostic observed wrapper/gateway processes and task homes still present at the 60-second observation. It also found no Hermes process after the PLE stack teardown, so host-side leakage was not established. | Real local subprocess tests cover normal leader exit with a child inheriting output pipes (now completes in under five seconds), cancellation, and deadline stop; child process groups are terminated. Gateway dummy-process tests cover verified kill, foreign/unverified record rejection, and missing-record ambiguity. | Detached Hermes gateway startup/stop and container teardown were not exercised. Ambiguous/no PID record causes the home to be retained; actual runtime evidence must determine whether this happens during normal startup and whether container teardown is the final cleanup boundary. |

### D3 investigation finding: inherited pipe hang

An initial real local subprocess test exposed a specific lifecycle failure: a normally exited leader spawned a sleeping child that inherited the parent's stderr pipe. `asyncio.Process.wait()` did not resolve while the inherited pipe remained open, so the cleanup code was never reached until the child exited about 60 seconds later. `run_process` now polls the subprocess leader's `returncode` (set by the asyncio child watcher independently of pipe EOF), then enters bounded process-group shutdown. The regression asserts prompt completion and child termination. This is evidence for the local subprocess path; it does not establish how Hermes' detached gateway behaves inside PLE's task and serve containers.

## Phase 5 re-evaluation: t1–t10

The Phase 5 observations below remain the comparison baseline. The Phase 6 items are **re-evaluation status**, not newly rerun t1–t10 results. Docker and the pinned Hermes runtime were unavailable, so none of the runtime-level checks can be recertified in this phase.

| Test | Phase 5 baseline | Phase 6 re-evaluation | Evidence/blocker |
|---|---|---|---|
| t1 — pinned runtime/build | Diagnostic pinned image was built; install/pin check passed in the substituted environment. | **NOT RERUN** | No Docker or `uv`; static pin test and exact source checkout only. |
| t2 — terminal isolation | Passed in Phase 5 D1 diagnostic. | **NOT RERUN** | No task/serve containers. Existing provider/unit tests are not runtime evidence. |
| t3 — filesystem tools | Passed in Phase 5 D1 diagnostic. | **NOT RERUN** | No task container. |
| t4 — large output/paging | Passed in Phase 5 D1 diagnostic. | **NOT RERUN** | No task container. |
| t5 — MCP deferred tools | Passed after correcting the diagnostic probe to use `tool_search`/`tool_describe`/`tool_call`. | **NOT RERUN** | No task container or model request. |
| t6 — stream-JSON final answer | Passed in Phase 5 D1 diagnostic. | **PARTIALLY COVERED LOCALLY** | Mocked `serve.solve()` event parsing only; not a Hermes stream. |
| t7 — token accounting | Failed in Phase 5: old input 15,758 vs expected 10,414. | **UNIT/MOCKED REGRESSION PASS; runtime NOT RERUN** | Exact before-values retained above; no scripted model. |
| t8a — deadline stop/partial answer/usage/process cleanup | Phase 5 diagnostic recorded partial answer, zero usage despite a completed call, and in-container processes/home at observation. | **UNIT/LOCAL PROCESS TESTS PASS; runtime NOT RERUN** | Real local deadline path terminates process group. No answer/model/usage behavior with pinned Hermes tested. |
| t8b — cancellation | Phase 5 diagnostic preserved partial answer and returned within grace, but process/home remained at observation. | **UNIT/LOCAL PROCESS TESTS PASS; runtime NOT RERUN** | Local cancellation and existing partial-answer parsing are covered; no runtime cancellation. |
| t8c — slow model/in-flight request | Phase 5 diagnostic response was cut off; cleanup remained uncertain in-container. | **NOT RERUN** | Requires scripted-model container run. |
| t9 — cross-task state/home isolation | Phase 5: task state isolation passed, per-task homes remained at the check. | **ISOLATION CONFIG TEST PASS; cleanup runtime NOT RERUN** | Unique-home test and mocked cleanup checks pass; no sequential PLE tasks. |
| t10 — process-count/no post-completion request | Phase 5: no later model request observed, but serve process count rose; teardown found no host-side leftover Hermes process. | **NOT RERUN** | No PLE stack to observe. No claim of process-leak resolution. |

## Required commands and limitations

- `python3 -m compileall .` — passed.
- `python3 -m unittest discover -s tests -v` — passed via `/tmp/phase6-tests/bin/python`: 61 tests, including local subprocess lifecycle tests. The same command under system Python ran 13 tests and failed to import five modules because `websockets` is absent from that interpreter; it is an environment/dependency failure, not a test assertion failure.
- `python -m kit validate ../hermes-ple-engine` — first attempted with system Python and unavailable (`No module named kit`); rerun successfully with `PYTHONPATH=/tmp/ple-benchmark` and the temporary venv because system Python lacked PyYAML.
- `uv run python -m kit check ../hermes-ple-engine` — attempted; exited 127 because `uv` is not installed. Docker and model-proxy runtime/credentials are also unavailable, so the check could not proceed. No credentials were requested or fabricated.
- `python3 -m compileall .` and all local tests do not execute pinned Hermes or establish that Hermes reaches a model endpoint.

## Remaining blockers and acceptance

1. Run the adapter in the actual pinned Hermes/Python 3.14 PLE runtime and capture evidence that the first model request is made. This is the user's explicit acceptance criterion and remains **unmet**.
2. Run `uv run python -m kit check ../hermes-ple-engine` and the scripted-model t1–t10 suite in an environment with Docker, `uv`, official/runtime-compatible images, and reachable scripted-model networking.
3. Re-evaluate t8a/t8b/t8c/t9/t10, specifically whether the detached gateway exits and whether task home deletion is safe. Container teardown may own final cleanup; current evidence does not establish a host leak. The fail-closed missing-PID-record path deliberately retains the home and needs runtime observation.
4. Re-run usage checks with scripted runtime: normal completion, malformed/missing tokens, and deadline termination after a model call. Preserve the rule that zero or unknown usage is not fabricated.
5. Repeat the Phase 5 evaluation only when the dataset, judge, and model infrastructure are available. No Phase 6 task score or success rate is claimed.

No changes were made to benchmark task instructions, scoring, safety, constraint checks, or the pinned Hermes commit. The implementation is ready for runtime verification, not acceptance or merge.
