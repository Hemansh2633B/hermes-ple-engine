# Phase 6.5 — Hermes PLE runtime acceptance & integration proof

**Status: BLOCKED — hosted `kit validate`/`kit check` and runtime ran, but t8b repeatedly fails to observe closure of the delayed model stream; no runtime acceptance is claimed.**
**Current branch:** `arena/5b1db7a5-hermes-ple-engine`, fast-forwarded to latest observed `origin/main` at `32e18923afeebc5173dc9c58a0529372ba6f8a39` after Phase 6 PR #4 was found already merged on GitHub.
**Requested pinned Hermes SHA:** `a6a705983d77be85fa50121eb5f7768f4f6c321d`
**Machine-readable results:** [`phase6.5-runtime-results.json`](phase6.5-runtime-results.json)
**Reproducible command:** [`scripts/run-runtime-acceptance.sh`](../../scripts/run-runtime-acceptance.sh)
**Hosted workflow:** [`.github/workflows/runtime-acceptance.yml`](../../.github/workflows/runtime-acceptance.yml)

## Acceptance decision

This workspace cannot run the requested live container acceptance: Docker Engine and `uv` are not installed, and only Python 3.11.2 is available locally. Therefore the exact `uv sync --locked --python 3.14` production installation, `kit check`, scripted-model task runtime, and t1–t10 suite have **not** executed here. Python unit tests, `kit validate`, source inspection, or an unstarted workflow are not substitutes for runtime evidence.

A hosted GitHub Actions workflow was added to run the real production installation and submission in an Ubuntu 24.04 Docker environment. It uses Python 3.14, a PLE checkout pinned to the existing CI revision, the exact Hermes source SHA, the Phase 5 deterministic Anthropic-compatible model, `kit validate`, `kit check`, and an expanded t1–t10 runner that starts the `submission.yaml` serve command unchanged. The runtime runner contains no D1 wrapper, no import-time monkeypatch, no production source rewrite, no `--frozen`, and no alternate dependency install. Hosted run [51118142007](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51118142007) checked out the submission, pinned PLE and Hermes sources, set up Python 3.14 and `uv`, and passed the Docker availability/base-image step, but the main install/check/runtime step failed. A diagnostic run [51119123095](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51119123095) identified the phase as `kit-validate`. A follow-up run [51119394939](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51119394939) surfaced the concrete harness issue: `uv run --project` created the PLE dependency environment but `python -m kit` could not import the checkout source (`No module named kit`). The runner now explicitly adds the pinned PLE source checkout to `PYTHONPATH`, matching the successful local validation setup. On corrected run [51119630715](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51119630715), hosted `kit validate`, `kit build` (including the production install), and `kit check` completed far enough to reach the t1–t10 runtime runner. The instrumented rerun [51121827650](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51121827650) completed the runtime suite and reported all required IDs present; t8b was the sole non-PASS result. The first t8b attempt returned after 8.5 seconds with no partial text or client-closed model-stream marker; its cancellation timer was only five seconds, plausibly firing before Hermes entered the intentionally delayed reply. Run [51124382793](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51124382793) lengthened cancellation to 30 seconds and correctly preserved `PARTIAL-BEFORE-CANCEL`, but did not observe the fake endpoint's client-close marker within the three-second post-cancel idle window. Since that endpoint sends a keepalive ping every five seconds before detecting a broken stream, the acceptance observer was extended to eight seconds. Run [51126711440](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51126711440) still lacked the fake endpoint's write-error marker after that window, although its result summary confirms model POST turns 0 and 1 and no post-completion model request. Crucially, its PLE egress log also records the active POST connection as `closed` at the 30-second cancellation, with the matching host/port and bytes transferred. The fake model does not necessarily observe an HTTP peer's graceful TCP close as a failed write, so the endpoint marker alone is not a reliable closure test. The latest runner correlates turn 1 to its PLE egress `allowed`/`closed` lifecycle pair and retains the endpoint note as supplementary evidence; production adapter behavior remains untouched. The correlated t8b rerun and evidence review are still required; acceptance remains blocked. **The workflow failure is not an acceptance result; this report remains blocked.**

The model service is deterministic scripted test infrastructure, not a real language model, not a competition model proxy, and not a benchmark-quality result. The local key is a disposable protocol-test string; it is not a credential. The Phase 5 fake endpoint redacts its authorization/API-key header before writing request logs.

## Local environment inspection

| Check | Observed |
|---|---|
| OS / architecture | Linux `x86_64`; kernel `6.1.158+` |
| Python | `Python 3.11.2`; not the required Python 3.14 runtime |
| `uv --version` | `uv: command not found` |
| `docker info` | `docker: command not found`; no Docker daemon access |
| Git | `git version 2.39.5` |
| Free space | 19 GiB available at inspection |
| Hermes checkout | `/tmp/hermes-pin`, HEAD verified as `a6a705983d77be85fa50121eb5f7768f4f6c321d` |
| PLE checkout | `/tmp/ple-benchmark`, HEAD `40357c967e22240509792623c54ffd4a61e044d3` (same revision pinned by existing CI) |
| Docker image availability | Not inspectable locally because Docker is absent |
| Dependency download availability | Not tested with the production installer locally; only Git checkouts and test-package dependencies from prior Phase 6 work are present |
| Model proxy | No competition proxy credentials/configuration present; none requested, fabricated, or written to repository |

The working tree's inherited Phase 6 unit-test environment is a temporary venv at `/tmp/phase6-tests`; it is not the submission's Python 3.14 environment. This phase's local static check is limited to syntax/YAML validation of the newly added acceptance harness.

## Reproducible hosted setup

The workflow performs these steps in order:

1. Checks out this submission, Google Research PLE at `40357c967e22240509792623c54ffd4a61e044d3`, and Hermes at the exact pinned commit.
2. Sets up Python 3.14, `uv`, and an Ubuntu 24.04 Docker Engine; pulls `python:3.12-slim` for the PLE task container.
3. Starts the Phase 5 fake Anthropic Messages/OpenAI-compatible endpoint on the host. PLE's egress path maps the local endpoint to `host.docker.internal`; the test key is passed only as a workflow environment value and the server redacts it from logs.
4. Runs `uv run --project <PLE> --python 3.14 python -m kit validate <submission>`.
5. Runs `uv run --project <PLE> --python 3.14 python -m kit build <submission> --rebuild`. The kit executes the unmodified `submission.yaml` install line, including the pinned Hermes clone assertion, `uv sync --locked --no-dev --extra anthropic --extra mcp --python 3.14`, thinking policy patch, bytecode compilation, and serve-image build. Full builder/install/image logs are saved as CI artifacts.
6. Runs official `kit check` against the deterministic endpoint.
7. Runs `scripts/runtime_acceptance.py` against the built image. The runner uses the production `serve` command from `submission.yaml`; it does not wrap `serve.solve`, alter `Events`, patch `taskbridge`, or rewrite config/argv.
8. Uploads environment, Docker, install/build, readiness, fake-model request, per-test, and machine-readable result files. The complete generated bundle is deliberately excluded from upload.

Direct local invocation, after preparing the exact dependencies and checkouts:

```bash
PLE_BENCHMARK=/path/to/ple-benchmark \
HERMES_PIN=/path/to/hermes-pin \
OUT=/tmp/hermes-ple-phase6.5 \
./scripts/run-runtime-acceptance.sh
```

The script fails before testing if Docker, `uv`, Git, Python 3.14, the pinned PLE tree, or the exact Hermes checkout is absent or incorrect. It invokes the official readiness commands and returns nonzero when any required runtime result is missing or not PASS. The optional `--only` flag in the Python runner is for reproducing/debugging individual tests; a partial run cannot be marked accepted.

## Installation and readiness evidence

No production installation log exists yet because this host cannot execute Docker or `uv`. On a completed hosted run, artifacts will include:

- `kit-work/build.log` — the exact production install procedure output, including locked dependency resolution and Hermes source pin check.
- `kit-work/builder.log` and `kit-work/serve-image.log` — builder/image construction output.
- `kit-validate.log` and `kit-check.log` — official readiness commands.
- `environment.txt`, `docker-info.txt`, `docker-images-after.txt`, `serve-image.txt` — environment and image evidence.
- `model-requests.jsonl` — deterministic endpoint request/response records with auth values redacted.
- `runtime/**` — per-test outcomes, task/serve logs, and timestamped process snapshots.

The previously completed Phase 6 `kit validate` was structural validation only. This phase's hosted `kit validate` and `kit check` have not yet produced observed results. No live-model request has been made.

## t1–t10 acceptance plan and current result

The test IDs retain the Phase 5 scenario definitions where they remain useful, but the new runner launches the production entry unmodified. The first hosted run failed in the combined install/check/runtime step, and the unavailable logs prevent determining whether the failure occurred before or during any test. All individual results therefore remain **UNKNOWN / NOT ACCEPTED**, not PASS; the local host also cannot execute them.

| ID | Runtime assertion | Current result |
|---|---|---|
| t1 | Inspect installed executable, Python, source hashes against the pinned Hermes checkout; launch real PLE task through production `serve` and confirm first model POST, task file creation, and final answer. | **BLOCKED — no Docker/uv/Python 3.14 locally; hosted run pending** |
| t2 | Model-directed terminal command reports task-container hostname/canary, writes only in task container, and cannot see serve-only `/opt/harness`. | **BLOCKED — not executed** |
| t3 | Task-container byte-exact Unicode write, seeded file read, patch, and search. | **BLOCKED — not executed** |
| t4 | Large stdout head/tail, oversized command staging, large file and paged read. | **BLOCKED — not executed** |
| t5 | Deferred MCP search/describe, two MCP calls, successful result and intentional error; observe no new MCP POST after task completion. | **BLOCKED — not executed** |
| t6 | Real Hermes stream path completes tool-use/tool-result turn and returns exact scripted final answer; result usage arrives through the PLE usage frame. Raw JSONL is not teed by wrapping the production adapter. | **BLOCKED — not executed** |
| t7 | Five scripted model replies aggregate input 10,414 (including cache-read 5,000/cache-write 344), output 210; adapter reports input 10,414, output 210, cache-read 5,000. | **BLOCKED — not executed** |
| t8a | 30-second task deadline during a terminal `sleep 600`; partial result, deadline margin, bounded return, process termination, home cleanup and late request checks. | **BLOCKED — not executed** |
| t8a usage | Report usage only if a verified Hermes result is observed; never synthesize counts for an interrupted call with no result. | **BLOCKED — not executed** |
| t8b | Evaluator cancellation during a delayed model response; preserve partial text, stop request/process promptly, no late model call. | **FAIL on run 51121827650 — 5-second trigger ended before partial text/stream-close evidence; retest with 30-second trigger pending** |
| t8c | Deadline during a delayed model response; client stream closure, no surviving Hermes, and cleanup state. | **BLOCKED — not executed** |
| t9 | Run task A then task B in one serving process; verify skill/todo state does not cross task homes. | **BLOCKED — not executed** |
| t10 | Timestamped PID/PPID/PGID/SID/state/command snapshots; no Hermes/terminal survivor, no late model request, task-specific homes removed or explicitly retained fail-closed, before stack teardown. | **BLOCKED — not executed** |
| t10-teardown | Capture Docker-host PID/PGID identities before stack removal; verify serve/task containers are gone, none of their process identities survive, and unrelated pre-existing Hermes processes remain. | **BLOCKED — not executed** |

The Python runtime runner writes a full JSON outcome and timestamps for each observation. The reporter only marks a suite accepted when the entire required result-ID set is present and every result is PASS. A subset run intentionally records `accepted: false`.

## Process and task isolation evidence

No serving/task container existed locally, so there are no Phase 6.5 process identities, gateway PID records, home-deletion observations, or before/after teardown scans to report. The existing Phase 6 local subprocess tests are not substitutes for the detached Hermes gateway in a PLE serve container.

The hosted runner records serve/task process rows with PID, PPID, PGID, SID, state, elapsed time, and command while each test runs and after it returns. It checks Hermes process presence and `/tmp` homes before the PLE stack is torn down. Task terminal descendants are checked in the task container. t5's local MCP stub logs only request markers and the suite compares its count immediately after done and after an idle window. The egress and model logs are also retained. The workflow will preserve all process records even if an assertion fails, so failures can be triaged without weakening the cleanup checks.

## Benchmark preflight

Not started. Dataset download, model proxy/judge configuration, and the official 29-task evaluation resource estimate must wait until the exact runtime install, model handshake, end-to-end t1–t10 suite, and `kit check` have passed. The full benchmark is not launched by this workflow.

## Final disposition

**NOT ACCEPTED YET.** The required acceptance proof depends on a completed, inspectable hosted Docker run. The workflow and reproducible command are prepared, but no run output is available in this report. Do not merge or represent the submission as runtime-accepted until the hosted evidence confirms the pinned install, the first deterministic model request, task isolation, MCP, accounting, deadlines/cancellation, and cleanup.
