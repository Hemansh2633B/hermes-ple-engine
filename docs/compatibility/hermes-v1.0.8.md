# Hermes v1.0.8 compatibility audit

**Status:** initial source audit and first-pass terminal import migration  
**Target Hermes commit:** `a6a705983d77be85fa50121eb5f7768f4f6c321d`  
**Hermes fork:** `Hemansh2633B/hermes-agent`, branch `ple/v1.0.8`  
**PLE adapter:** `Hemansh2633B/hermes-ple-engine`

## Scope

This change covers the first three migration stages:

1. Audit the existing PLE adapter against the pinned Hermes source.
2. Update the terminal backend imports to the v1.0.8 module layout.
3. Pin the PLE build to the user's fork and exact commit.

It deliberately does not migrate the generated Hermes configuration in `serve.py`, add Splendor, or claim that the end-to-end PLE evaluation passes.

## Compatibility findings

| Area | Existing adapter | Hermes v1.0.8 observation | Status |
|---|---|---|---|
| CLI query input | `--query-file` | Present in `hermes_cli/_parser.py` | Source-verified |
| JSONL output | `--format stream-json` | Present; accepted for single-query mode | Source-verified |
| Run budget | `--run-budget` | Present | Source-verified |
| Session source | `--source tool` | Present | Source-verified |
| Rule suppression | `--ignore-rules` | Present | Source-verified |
| Non-interactive approvals | `--yolo` | Present | Source-verified |
| Terminal provider | Plugin registration via `register_terminal_environment_provider` | Provider abstraction remains present | Source-verified |
| Terminal base class | `tools.environments.base` | Legacy import is a generated compatibility shim; implementation moved | Migrated to current path |
| Process handle adapter | `tools.environments.base_output` | Old module path is absent; implementation moved to `terminal_backends.environment_output` | Migrated to current path |
| Thinking policy | Install-time textual patch | Function and historical anchor still exist, but route semantics must be revalidated | Pending |
| Generated config | Legacy Hermes config keys | Not yet audited against v1.0.8 config parser/schema | Pending stage 4 |
| Full task lifecycle | PLE relay + Hermes process | Needs runtime/integration test in the official container | Not yet verified |

## Source-level migration

`task_env/__init__.py` now imports:

- `TerminalEnvironmentProvider` from `agent.terminal_env_provider`.
- `BaseEnvironment` from `terminal_backends.environment`.
- `_ThreadedProcessHandle` from `terminal_backends.environment_output`.

The implementation retains the existing PLE relay behavior for command execution, stdin, bounded output retrieval, file access and working-directory setup.

**Known technical debt:** `_ThreadedProcessHandle` is underscored and therefore an internal Hermes implementation detail. This first-pass port uses the v1.0.8 location to keep the existing adapter behavior while minimizing changes. A follow-up should prefer the public `ProcessHandle` protocol and `ScriptBackend` extension interface if it can preserve streaming, cancellation and process lifecycle semantics. The current remote command is bounded by the PLE exec timeout; immediate cancellation of an in-flight relay request has not been demonstrated.

## Reproducible Hermes pin

`submission.yaml` now clones the fork's `ple/v1.0.8` branch and rejects the installation unless HEAD equals:

```text
a6a705983d77be85fa50121eb5f7768f4f6c321d
```

The Hermes lockfile remains authoritative through `uv sync --locked`.

## Required follow-up validation

Before calling the adapter compatible, run in the official PLE environment:

1. `uv run python -m kit check .`
2. A smoke task that executes shell commands in the task container.
3. A filesystem smoke task that reads and writes a file through Hermes.
4. An MCP discovery and invocation smoke task.
5. A JSONL stream test confirming text, tool events, final text and token usage.
6. A timeout/cancellation test confirming no task command continues beyond the accepted lifecycle policy.

The install-time thinking patch and the generated Hermes config need separate review. A successful source import or compile check is not proof that either behavior is correct.

## Licensing and provenance

The copied PLE adapter files retain their original Google LLC Apache 2.0 notices. Hermes remains separately distributed under its upstream MIT license. Keep both notices and their respective license files when packaging the combined system.
