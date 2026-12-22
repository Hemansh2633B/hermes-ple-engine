# Hermes PLE Engine

A PLEBench submission harness based on the Hermes Agent runtime.

## Current migration target

- Hermes fork: https://github.com/Hemansh2633B/hermes-agent
- Hermes branch: `ple/v1.0.8`
- Pinned Hermes commit: `a6a705983d77be85fa50121eb5f7768f4f6c321d`
- Benchmark: https://github.com/google-research/ple

This repository began from Google's official `sample_submissions/hermes-opus` adapter. The adapter is being ported from its original Hermes v0.22.2 pin to the exact Hermes v1.0.8 commit above.

## Architecture

For each PLE task, `serve.py` receives the evaluator's WebSocket task session. `taskbridge.py` provides the task protocol and local relay. The Hermes `task_env` terminal plugin routes shell and file operations into the isolated task container. Task-provided MCP servers are exposed through the relay.

## Status

The first migration pass updates the terminal environment imports and pins the Hermes source commit. This is **not yet an end-to-end compatibility claim**. The generated Hermes configuration, thinking-policy behavior, runtime lifecycle, and official evaluation still require validation.

See [docs/compatibility/hermes-v1.0.8.md](docs/compatibility/hermes-v1.0.8.md) for the source audit and pending checks.

## Local validation

From the PLE benchmark repository, use its documented environment and commands:

```bash
uv run python -m kit check ../hermes-ple-engine
uv run python eval/run.py ../hermes-ple-engine
```

The evaluation command requires the appropriate model proxy credentials and should be run only after the readiness check passes.

## Licensing

The PLE adapter files retain their original Google LLC Apache 2.0 notices. Hermes Agent is distributed separately under its upstream MIT license. Consult each repository's license for its terms.
