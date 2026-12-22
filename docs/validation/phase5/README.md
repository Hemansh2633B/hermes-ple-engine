# Phase 5 artifact index

Start with [`REPORT.md`](REPORT.md). It records scope, outcomes, confirmed defects, diagnostic-only deviations, and the limits on conclusions.

## Contents

- `evidence/logs/` — command logs from static checks, unit tests, kit checks, smoke diagnostics, and evaluation preflight.
- `evidence/results/` — machine-readable summaries for the D1 suite, deferred MCP follow-up, and corrected cancellation probe.
- `repro/stage3-driver.py` and `repro/fake_model.py` — diagnostic live-test harness and deterministic model stand-in (not an LLM).
- `repro/build-docker.sh`, `repro/build-python.sh`, `repro/mkrootfs.py`, `repro/import-images.sh` — sandbox-only source-build/substitute-image utilities.

The utilities retain sandbox assumptions such as `/home/user/p5/build`, `/home/user/ple-benchmark`, Docker, and a proxy CA. They are preserved for auditability, not advertised as turnkey general-purpose scripts. The D1 driver variant is explicitly diagnostic and does not represent the submitted adapter.

The repository CI workflow at `.github/workflows/ci.yml` runs Python compilation and all unit tests on Python 3.11 and 3.14, plus `kit validate` against the pinned PLE benchmark revision. It does not run `kit check` or the full model-backed evaluation: those require Docker/model infrastructure, and the adapter currently has the documented D1 blocker. Hosted run `51109279362` passed all three jobs.

## Evidence map

| Evidence | File(s) |
|---|---|
| Static validation, bare Python import errors, venv tests, kit validate | `evidence/logs/s1-*.log` |
| Kit check without model settings, locked build failure, frozen/substitute build and smoke failure | `evidence/logs/s2-*.log` |
| Original as-is smoke and D1 diagnostic runs | `evidence/logs/s3-*.log`, `evidence/results/` |
| Eval preflight blockers | `evidence/logs/s4-*.log` |

Some large build outputs and the 283 MiB bundle are intentionally not included. The Stage 2 logs preserve the relevant error and check output.
