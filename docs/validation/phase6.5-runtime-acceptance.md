# Phase 6.5 — Hermes PLE runtime acceptance & integration proof

**Status: PASS — Phase 6.5 deterministic scripted-runtime acceptance completed in two hosted runs. This is protocol/runtime proof only, not real-model benchmark acceptance.**
**Current branch:** `arena/5b1db7a5-hermes-ple-engine`, fast-forwarded to latest observed `origin/main` at `32e18923afeebc5173dc9c58a0529372ba6f8a39` after Phase 6 PR #4 was found already merged on GitHub.
**Requested pinned Hermes SHA:** `a6a705983d77be85fa50121eb5f7768f4f6c321d`
**Machine-readable results:** [`phase6.5-runtime-results.json`](phase6.5-runtime-results.json)
**Reproducible command:** [`scripts/run-runtime-acceptance.sh`](../../scripts/run-runtime-acceptance.sh)
**Hosted workflow:** [`.github/workflows/runtime-acceptance.yml`](../../.github/workflows/runtime-acceptance.yml)

## Acceptance decision

This workspace cannot run the requested live container acceptance: Docker Engine and `uv` are not installed, and only Python 3.11.2 is available locally. Therefore the exact `uv sync --locked --python 3.14` production installation, `kit check`, scripted-model task runtime, and t1–t10 suite have **not** executed here. Python unit tests, `kit validate`, source inspection, or an unstarted workflow are not substitutes for runtime evidence.

A GitHub Actions workflow runs the pinned submission in Ubuntu 24.04 with Docker and Python 3.14. The passing runs [51131560281](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51131560281) (manual dispatch) and [51131576567](https://github.com/Hemansh2633B/hermes-ple-engine/actions/runs/51131576567) (PR check) both completed successfully at submission commit `b1295250ec1c609f00ab06be7126d1b54a6f44f8`. Each completed the exact `submission.yaml` install/build (`uv sync --locked`, Hermes SHA `a6a705983d77be85fa50121eb5f7768f4f6c321d`), official `kit validate`, official `kit check`, and runtime suite. The workflow's structured result annotation reports `accepted: true`, a first `POST /v1/messages` for scripted scenario `smoke` / turn 0 using `claude-opus-5-5`, and PASS for all 14 required result IDs: t1–t10, t8a-usage, and t10-teardown. t8b passes using the PLE egress proxy's timestamp-correlated allowed/closed event for the active delayed POST; a fake-server broken-pipe note is supplementary, not required. No production adapter/lockfile behavior was changed during acceptance.

Artifacts were uploaded in both runs (for example, artifact `17579636122`, 736,899 bytes, for run 51131560281). Attempts to download the action log bundle and artifact ZIP from the GitHub-hosted blob endpoint returned EOF in this environment, so I could not inspect the raw per-test/process/install log files directly. The acceptance decision here is based on the completed job/step statuses and the workflow-emitted machine-readable runtime summary, which includes every required result ID, the first model request, and `accepted: true`; artifact metadata is also retained below. This is deterministic scripted protocol/runtime acceptance, not a real-model quality benchmark or the 29-task evaluation.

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

- **Exact production install/build: PASS** in both hosted runs. The successful runner advanced through official `kit validate`, `kit build` (which performs the exact unmodified `submission.yaml` install with `uv sync --locked --no-dev --extra anthropic --extra mcp --python 3.14` and the Hermes SHA assertion), then official `kit check`.
- **Pinned Hermes runtime: PASS** via t1 in the installed serve image; t1 compares the image's Hermes Python source hashes against the checked-out pinned source (the intentional thinking-policy patch is accounted for) and exercises the production serve entry.
- **First deterministic request: PASS.** The machine-readable run summary reports the first model POST as sequence 7, path `/v1/messages`, scenario `smoke`, turn 0, model `claude-opus-5-5`. Its deterministic reply requests `write_file` for `/app/hello.txt` with `HELLO\n`.
- **Artifact records:** run 51131560281 artifact 17579636122 (736,899 bytes, SHA-256 `2d62aa5fb074800bf00734ff0ace7d1a98a59edccd053951bc0454cdb676d744`) and run 51131576567 artifact 17580090649 (745,209 bytes, SHA-256 `8f2cc4b4f3eb419580057c4d49946935611a26f900cb5f4f8c325f0742d33545`). Both are retained by GitHub through 2027-01-21.
- The workflow uploaded install/build/readiness logs, request log, per-test JSON and process/container snapshots. `gh run download` and log-download calls failed with EOF from the GitHub blob storage endpoint, so the raw files could not be opened from this sandbox. I inspected the successful job step statuses and emitted machine-readable summary annotations from both passing runs; both explicitly report `accepted: true`, the first request above, and every required result ID PASS. The artifact remains downloadable from the linked Actions run by a user with GitHub access.
- No real-model API request was made. The model endpoint is the Phase 5 deterministic protocol stub; its secret is disposable test data, redacted from logs, and not a competition credential.

## t1–t10 acceptance plan and current result

The test IDs retain the Phase 5 scenario definitions where useful. Both successful hosted runs launched the production `serve` command unmodified. The runner summary from run 51131576567 reports `accepted: true`, an empty `missing_result_ids` list, and PASS for every required ID. Run 51131560281 produced the same full-pass summary.

| ID | Runtime assertion | Current result |
|---|---|---|
| t1 | Pinned executable/Python/source hashes; first model POST; task file and final answer through production `serve`. | **PASS — runs 51131560281 and 51131576567** |
| t2 | Task-container shell/hostname/canary; writes inside task container, cannot see serve-only `/opt/harness`. | **PASS — both hosted runs** |
| t3 | Byte-exact Unicode write, seeded file read, patch, and search. | **PASS — both hosted runs** |
| t4 | Large stdout head/tail, oversized command staging, large file and paged read. | **PASS — both hosted runs** |
| t5 | Deferred MCP search/describe, successful and intentional-error calls; no post-done MCP POST. | **PASS — both hosted runs** |
| t6 | Real Hermes stream tool-use/tool-result turn, exact scripted final answer, verified usage frame. | **PASS — both hosted runs** |
| t7 | Five scripted replies: input 10,414 including cache reads 5,000/cache writes 344, output 210; adapter reports totals once. | **PASS — both hosted runs** |
| t8a | 30-second task deadline during `sleep 600`; partial result, process termination, cleanup and late-request checks. | **PASS — both hosted runs** |
| t8a usage | Usage only if a verified Hermes result exists; no synthesized interrupted-call usage. | **PASS — both hosted runs** |
| t8b | Cancellation during delayed model response; preserve partial text, terminate process, close active POST through PLE egress, no late model call. | **PASS — both hosted runs; closure correlated to turn-1 egress `allowed`/`closed` events** |
| t8c | Deadline during delayed model response; stream closure, no Hermes survivor, cleanup. | **PASS — both hosted runs** |
| t9 | Two tasks in one serve process; skill/todo state does not cross task homes. | **PASS — both hosted runs** |
| t10 | Process identity snapshots; no Hermes/terminal survivor or late model request; safe task-home cleanup. | **PASS — both hosted runs** |
| t10-teardown | Host PID/PGID snapshots before/after stack removal; serve/task processes gone, unrelated Hermes process preserved. | **PASS — both hosted runs** |

The Python runtime runner writes a full JSON outcome and timestamps for each observation. The reporter only marks a suite accepted when the entire required result-ID set is present and every result is PASS. A subset run intentionally records `accepted: false`.

## Process and task isolation evidence

The successful hosted results report the in-container and host-side lifecycle checks passing: task-specific homes removed or retained only with an explicit fail-closed warning, no Hermes or terminal survivors after task completion/cancellation, no post-done model/MCP request, and no container process identity remaining after PLE stack teardown. The t8b record correlates the active delayed model turn (turn 1) to the matching PLE egress `allowed`/`closed` lifecycle pair at cancellation. The fake endpoint did not always report a broken-pipe write, so that server-side observation remains supplementary; the PLE proxy's close event is the transport-close evidence used in the final assertion. Raw timestamped process logs are in the GitHub artifacts, which could not be downloaded here (see artifact metadata above).

## Evaluation preflight — inspected after runtime acceptance

The PLE `eval/README.md` and `eval/run.py` preflight requirements were reviewed after both runtime runs passed. **The full evaluation is not ready and was not launched.** This sandbox has no local Docker Engine, `uv`, Harbor 0.20.0, declared-model proxy configuration, judge configuration, or Hugging Face dataset credential/cache. Secret checks only tested whether environment variables were set; no values were requested, printed, or fabricated. The sandbox's outbound-host allowlist does not include the Hugging Face dataset host, and the earlier Phase 5 attempt recorded a TLS failure when trying to fetch it.

Readiness requirements from the pinned PLE evaluation docs include:

- Docker and `uv`, Harbor 0.20.0 with `websockets`, and roughly 10 GB free disk for base images plus world images; the full 29-task set uses a 6-CPU/16.25-GB slot for its largest task and 12 rubric tasks have world images totaling about 17 GB.
- For this `google-cloud/claude-opus-5-5` entry, reachable `MODEL_PROXY_URL` and `MODEL_PROXY_KEY`.
- For rubric and `checks-judge` tasks, a reachable judge via `JUDGE_BASE_URL`/`JUDGE_API_KEY`, or an eligible proxy/own-model fallback; judge model defaults to Claude Opus 5.5.
- Hugging Face read access and `HF_TOKEN` or a pre-downloaded dataset cache (29 public dev tasks).

The required runtime `kit check` passed only against the deterministic scripted endpoint; that does not establish real model-proxy or judge availability. No 29-task run, scoring, dataset download, or real-model benchmark claim is made. Do not launch the evaluation until these preflight dependencies are provisioned and checked.

## Final disposition

**Phase 6.5 deterministic scripted-runtime acceptance: PASS.** Two independent hosted runs passed exact pinned installation/build, official `kit validate`, official `kit check`, the first deterministic model request, all required t1–t10 runtime assertions (including token accounting, MCP, deadlines, cancellation, isolation, and teardown), and machine-readable acceptance (`accepted: true`). Production adapter behavior and lockfiles were not changed to obtain the result.

**Real-model evaluation / 29-task score: NOT RUN.** The preflight was inspected and is currently blocked by missing local Docker/uv/Harbor, live model/judge proxy setup, and Hugging Face dataset access. The hosted scripted model proves protocol/runtime integration only, not reasoning quality or benchmark performance. PR #5 remains open and was not merged by this work.
