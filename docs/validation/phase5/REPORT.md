# Phase 5 validation — Hermes v1.0.8 PLE adapter

**Run date:** 2026-12-22 (UTC)
**Repository:** `Hemansh2633B/hermes-ple-engine`, branch `arena/dd4dfadb-hermes-ple-engine`, based on `2c93a035b66d7ea7f99ccf819835007041827943` (`main`).
**Pinned Hermes source:** `Hemansh2633B/hermes-agent`, branch `ple/v1.0.8`, commit `a6a705983d77be85fa50121eb5f7768f4f6c321d`, also the upstream v1.0.8 tag target.

## Executive summary

The adapter is structurally valid and all 44 mocked unit tests pass in a dependency-complete test environment. Live validation exposed a **release-blocking CLI incompatibility**: `serve.py` passes `--run-budget` to Hermes v1.0.8's one-shot gateway command, which rejects the option and exits before making any model request. Consequently, the unmodified adapter cannot complete the PLE smoke test or any evaluation task. A diagnostic-only wrapper moved the budget to Hermes' suggested `agent.run_budget_seconds` config setting so other behaviors could be examined; those results are diagnostic, not a passing submission.

That diagnostic confirmed a **token-accounting defect**: the adapter adds cached tokens to an input-token count that already includes them. It also surfaced lifecycle issues: the gateway process and per-task home were still present in the serve container at checks made up to 60 seconds after task completion/cancellation. Task state did not leak between tasks, and no new model requests were observed after completion in the tested cases.

Stage 4 produced no task results or score. The dataset could not be downloaded, and no real model endpoint was accessible. Therefore Stage 5 cannot responsibly provide scored-task failure classes or rank model/task bottlenecks. The observed engineering blockers are listed instead.

**No production adapter code was changed in this validation.** This report, its reproducibility/evidence files, and the CI workflow are non-production additions in this branch. The hosted CI workflow now runs the full mocked unit suite on Python 3.11 and 3.14, compiles the Python sources, and runs `kit validate` against the pinned PLE benchmark revision. The latest hosted run (GitHub Actions run `51109279362`) passed all three jobs.

## Stage results

| Stage | Result | Evidence / qualification |
|---|---|---|
| 1 — static and unit validation | **PASS with caveats** | `compileall` passed; `kit validate` returned `ok`; 44/44 mocked tests passed using the test venv. Bare system Python reported `Ran 12 tests, errors=4`: four test modules failed import because `websockets` was absent, so they did not run. The other 8 tests ran. |
| 2 — `kit check` | **BLOCKED / FAIL** | With the unmodified install command, build failed at `uv sync --locked` while fetching `kittentts==0.8.1` from an unreachable GitHub release asset. With a sandbox-only `--frozen` copy and substitute base images, submission/build/model/listen passed, but smoke failed: Hermes made 0 model requests and did not create `/app/hello.txt`. Cancel and later checks were not reached. |
| 3 — live smoke tests | **MIXED; original run BLOCKED by D1** | On the unmodified adapter, only t1 could be meaningfully established; t2–t10 were blocked because Hermes exited before contacting the scripted model. Under the D1 diagnostic variant: t2, t3, t4, t5, and t6 passed; t7 failed; deadline/cancel cleanup checks failed; t9 state isolation passed but home cleanup failed; t10's process-count check failed. Details below. |
| 4 — evaluation | **NOT RUN TO SCORING** | `eval/run.py` first stopped for missing model-proxy settings. With placeholder proxy settings, dataset preflight failed to fetch the Hugging Face dev set (TLS connection closed). No task ran and no score was produced. |
| 5 — failure classes / bottlenecks | **NOT EVALUABLE** | There are no judged task outcomes. Counts or rankings inferred from mocked tasks or infrastructure failures would be misleading. |

### Stage 1 details

- The working tree was clean before adding this report; the submission's pin matched the fork branch and the upstream tag target.
- `compileall` and structural `kit validate` passed.
- The test venv ran **44/44** tests successfully (10 config, 10 events, 4 MCP, 12 taskbridge, 8 terminal). Warnings included an unclosed file and a never-awaited `FakeProc.wait` coroutine.
- Bare system Python ran 12 tests and had 4 import errors (config, events, MCP, taskbridge) from missing `websockets`. It is inaccurate to say that only 12 terminal tests ran: 8 tests ran; the other 4 were import errors.
- The suite is primarily mocked. In particular, the terminal tests replace Hermes internals and use fake subprocesses; the isolated-home test does not call `serve.solve`; token tests do not exercise the adapter's input-token arithmetic. These tests do not establish live process cleanup, exact usage accounting, or installation compatibility.

### Stage 2 details

1. The initial `kit check` stopped at model configuration (`MODEL_PROXY_URL` and `MODEL_PROXY_KEY` unset).
2. With a scripted local model, the **unmodified** install failed at `uv sync --locked`: the lock includes an extra's direct GitHub release-asset dependency on `kittentts==0.8.1`. The asset host was unreachable through the sandbox's TLS path. This extra was not needed by the selected install, but locked resolution still tried to fetch its metadata.
3. A sandbox-only clone changed `--locked` to `--frozen`; it built a 283 MiB bundle and passed submission, build, model, and listen checks. It is not the submitted tree. Smoke then reported `done after 0 request(s)` and no `/app/hello.txt`, consistent with D1. No cancellation check was reached.

### Stage 3 diagnostic findings

The base live suite used the PLE kit's Stack, Relay, DockerExecutor, and real task/serve containers. The results below use the pinned Hermes install, but use a **diagnostic-only D1 wrapper** that removes the unsupported CLI flag and writes the budget to config. Results from that variant must not be represented as results for the unmodified submission.

- **t1 — PASS:** pinned Hermes starts; image contents matched the pinned source except for the intended thinking-policy patch.
- **t2 — PASS:** terminal shell ran in the task container, not the serve container; container canary and file write checks passed.
- **t3 — PASS:** file read/write, Unicode and exact write bytes, patch, and search checks passed.
- **t4 — PASS:** large output, head/tail markers, oversized command staging, and paged file read checks passed.
- **t5 — PASS after correcting the diagnostic's expectation:** v1.0.8 did not place the task MCP functions directly in the first model tool list. It exposes a deferred-tool bridge. The initial scripted probe incorrectly treated the absence of direct function schemas as a failure. A follow-up used `tool_search`, `tool_describe`, and `tool_call`; it discovered both task tools, invoked `add_numbers(1234, 8766)` and the failing tool, received `SUM=10000`, and surfaced the scripted error. Relay HTTP requests were observed. This is a diagnostic-script correction, not an adapter defect.
- **t6 — PASS:** stream-JSON text, tool events, result event, and final message parsed correctly.
- **t7 — FAIL (D2):** with five scripted model calls, Hermes reported input 10,414, cache-read 5,000, cache-write 344, output 210. Input 10,414 already equals uncached input 5,070 plus both cache counts. The adapter reported 15,758 by adding cache-read and cache-write again; expected input is 10,414. Output and cache-read values matched.
- **t8a — FAIL (D1 diagnostic):** deadline-stopped run returned a partial answer before the limit, killed the foreground task command, and had no later model request. Usage was zero despite a completed model call. The serve container still showed the wrapper and Hermes gateway process, and a `hermes-*` home remained at the 60-second observation.
- **t8b — FAIL (D1 diagnostic):** a corrected cancellation probe returned `interrupted`/`cancelled (timeout)` within the grace period, preserved the partial answer, and showed no new model request after completion. Usage was zero. The wrapper, gateway process, and temporary home remained visible at the 60-second observation. The scripted model's in-flight response connection closed later; its server log recorded closure about 75 seconds after that request began.
- **t8c — FAIL (D1 diagnostic):** a deliberately slow model reply was cut off and the client stream eventually closed. The Hermes wrapper/gateway and temporary home were still present at the post-completion check. This is evidence of delayed/uncertain cleanup, not proof that processes survive container teardown.
- **t9 — PARTIAL:** task A's created skill/todo were not visible to task B, so state isolation passed. Both per-task homes were still listed after the run, so cleanup failed at the observation point.
- **t10 — FAIL on process count:** no new model request was observed after task completion, but the serve-container process count rose above baseline as Hermes gateway processes remained. The PLE stack was subsequently torn down; a host-side scan then found no leftover Hermes process. The test establishes in-container lingering, not a host process leak after container removal.

The original as-is run's apparent t8a/t10 passes were vacuous (Hermes never reached the model) and are not counted as passes.

## Confirmed defects and blockers

### D1 — unsupported `--run-budget` blocks every real task

`serve.py` adds `--run-budget` to the pinned Hermes `chat --format stream-json` invocation. Hermes v1.0.8 handles this one-shot chat through its gateway CLI, whose unsupported-option check rejects `run_budget` and explicitly directs callers to `agent.run_budget_seconds` in `config.yaml`. Hermes exits 2 before a model request. The adapter nevertheless returns a completed/done outcome with text equivalent to “hermes exited with code 2 without a final answer.” This is the primary release blocker. D1 diagnostic runs moved the budget into config solely to inspect downstream behavior; they do not fix or validate the submission.

### D2 — cache tokens are counted twice

The v1.0.8 result's `tokens.input` already includes cached input. The adapter currently reports `input + cache_read + cache_write`, producing 15,758 instead of 10,414 in the scripted usage case. Correct the usage contract/math and add a test that exercises the actual `serve.solve` path with cache read and write counts.

### Environment and evaluation blockers

- The sandbox could not reach the model APIs or Hugging Face dataset host; only a scripted model stand-in was usable.
- The official PLE base images could not be pulled. Docker was built from source and the substitute images were assembled from host Debian packages and trimmed CPython trees. A sandbox proxy CA was installed in these images. These are not official images.
- The sandbox builder used a `--frozen` copy of the entry, not the submitted `--locked` command. Its build result is diagnostic only.
- The driver wrapped the entry to tee raw stream-JSON to stderr; the D1 variant additionally patched `taskbridge.run_process` for budget placement. It was not a plain run of the submitted entry.
- The stand-in has deterministic scripted responses and token counts; it is not an LLM and says nothing about reasoning, task success, or real-provider compatibility.

## Stage 5 disposition

No scored evaluation was possible, so no empirical task failure classes, success rate, or model/task bottleneck ranking can be reported. The only evidence-supported engineering bottlenecks are: (1) the fatal Hermes CLI option mismatch, (2) token usage double-counting, (3) post-run gateway/home cleanup that was not complete within the observed window, and (4) build/evaluation dependencies on network assets unavailable in this sandbox. The third item needs confirmation under the official runtime and teardown lifecycle before being classified as a production leak.

## Evidence and reproduction files

- `evidence/logs/` — captured Stage 1–4 command logs, including the failed as-is and sandbox-substitute runs.
- `evidence/results/` — diagnostic JSON summaries for the D1 suite, MCP deferred-tool follow-up, and corrected cancellation probe.
- `repro/` — the scripted model, Stage 3 driver, and source-build/rootfs/import scripts used for this sandbox validation. The driver and image scripts are diagnostic support artifacts, not part of the submitted adapter. The build scripts contain the original `/home/user/p5/build` paths and require retargeting outside this sandbox.
- Stage 2 bundle tarballs (296 MiB combined) were removed after recording the logs to avoid carrying bulk artifacts into the repository.

No production fix is included. Recommended next step is to fix D1 and D2 in the adapter, then repeat `kit check`, the live smoke suite, and a real-model evaluation in an environment with official images, reachable model/dataset endpoints, and judge credentials.
