# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Hermes agent harness that runs one `hermes chat` process per task.

The `task_env` plugin runs Hermes terminal commands in the task container, and
Hermes file tools operate through that terminal. The task's MCP servers are
reached through the local relay.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import pathlib
import shutil
import signal
import sys
import tempfile
import time
from typing import Any

import taskbridge

HERE = pathlib.Path(__file__).resolve().parent
HERMES = "/opt/harness/venv/bin/hermes"
# hermes's own default turn cap: the task's time limit is what ends a run
MAX_TURNS = 500
# hermes is told to wrap up this long before the limit: at max effort one model
# call can take minutes
BUDGET_MARGIN_SEC = 600
STOP_BEFORE_SEC = 60
# Claude models come with an Anthropic endpoint (ANTHROPIC_BASE_URL) and use
# hermes's Anthropic provider. Any other model uses an OpenAI-compatible
# provider on MODEL_BASE_URL, defined in config.yaml under this name.
OPENAI_PROVIDER = "task-model"
OPENAI_KEY_ENV = "TASK_MODEL_API_KEY"
# thinking_patch.py makes hermes send Claude's earlier signed thinking back to
# the endpoint this variable names (otherwise hermes strips it for any endpoint
# but Anthropic's own)
NATIVE_THINKING_ENV = "HERMES_NATIVE_THINKING_BASE_URL"
# request timeout of hermes's side calls (the compressor's summary, image
# descriptions), and how long the summary may stream nothing: at max effort it
# can think for minutes before its first token
AUX_TIMEOUT_SEC = 1800
# Request timeout and stream-idle timeout for model calls, raised from hermes's
# defaults (1800 s and 90 to 180 s) so a max-effort reply that thinks silently
# for minutes is not cut off. They are set both in the provider config and in
# the environment, which some hermes code paths read instead.
REQUEST_TIMEOUT_SEC = 3600
STREAM_IDLE_SEC = 1800
TIMEOUTS = {
    "request_timeout_seconds": REQUEST_TIMEOUT_SEC,
    "stale_timeout_seconds": STREAM_IDLE_SEC,
}
TIMEOUT_ENV = {
    "HERMES_API_TIMEOUT": str(REQUEST_TIMEOUT_SEC),
    "HERMES_STREAM_STALE_TIMEOUT": str(STREAM_IDLE_SEC),
    "HERMES_API_CALL_STALE_TIMEOUT": str(STREAM_IDLE_SEC),
    "HERMES_STREAM_READ_TIMEOUT": str(STREAM_IDLE_SEC),
}
# Claude's context window, which the compressor's summary call is told (any
# other model's window hermes looks up itself)
CLAUDE_CONTEXT = 1_000_000
# turns a delegated subagent may take (hermes's default is 250)
DELEGATE_MAX_ITERATIONS = 50
# The model's highest reasoning level, as the evaluation server picks for a
# request that names none: max for Claude and GLM, high for the others (Gemini
# and gpt-oss refuse max). REASONING_EFFORT overrides it.
HIGHEST_EFFORT = (("claude", "max"), ("glm", "max"))
# Toolsets switched off: they need the internet, a display or a person, keep
# state between runs, or are not needed for one task in a container.
DISABLED_TOOLSETS = [
    "web",
    "search",
    "x_search",
    "browser",
    "vision",
    "video",
    "image_gen",
    "video_gen",
    "tts",
    "memory",
    "session_search",
    "cronjob",
    "clarify",
    "code_execution",
    "computer_use",
    "kanban",
    "connections",
]


PLE_TASK_GUIDANCE = """PLE execution protocol:
- First extract the requested outcome, explicit hard constraints, acceptance criteria, and required deliverables. The original task instructions below remain authoritative; do not substitute a generic deliverable or relax a hard constraint.
- Inspect the relevant workspace and available task tools before acting. Prefer the narrowest relevant tool path. When tool_search/tool_describe/tool_call are exposed, batch related searches and schema requests; batch independent operations only when the tool supports it.
- For engineering calculations, keep units explicit and independently check important conversions, arithmetic, dimensions, and boundary conditions. Do not invent measurements, records, or tool results. Make assumptions explicit only where the task permits them.
- Create or update every requested deliverable in the specified format and location. Reopen or inspect important outputs and verify that they exist, are readable, and satisfy the stated constraints and required values.
- Before finishing, check the deliverables against the original requirements. Report exact output paths, key verification results, and any unmet requirement or unresolved assumption honestly. Never claim an action succeeded without evidence.

Use the task-provided workspace and services as the source of truth. Avoid unrelated exploration or unnecessary tool calls."""


def build_task_prompt(instruction: str) -> str:
  """Prepend PLE-specific execution and verification guidance without rewriting the task."""
  if not isinstance(instruction, str):
    raise TypeError("task instruction must be a string")
  return (
      f"{PLE_TASK_GUIDANCE}\n\n"
      "--- Original task instructions (authoritative) ---\n"
      f"{instruction}"
  )


def reasoning_effort() -> str:
  """Returns the reasoning level hermes asks the task's model for.

  Returns:
    `REASONING_EFFORT` if set, else the model's level in `HIGHEST_EFFORT`, else
    `high`.
  """
  model = os.environ.get("MODEL_NAME", "").lower()
  return os.environ.get("REASONING_EFFORT") or next(
      (level for name, level in HIGHEST_EFFORT if name in model), "high"
  )


def run_budget(left: float | None) -> int | None:
  """Computes Hermes's positive wall-clock budget for a finite task.

  Hermes injects its wrap-up notice after 80% of `agent.run_budget_seconds`.
  The existing timing policy reserves `BUDGET_MARGIN_SEC` (or 40% of a short
  task) for that notice, ahead of `taskbridge.run_process` stopping the process
  `STOP_BEFORE_SEC` before the task deadline. A task without a deadline leaves
  Hermes's budget disabled.

  Args:
    left: Remaining task time in seconds, or `None` when there is no limit.

  Returns:
    A positive integer budget, or `None` when there is no deadline.
  """
  if left is None or isinstance(left, bool) or not isinstance(left, (int, float)):
    return None
  try:
    remaining = float(left)
  except (OverflowError, TypeError, ValueError):
    return None
  if not math.isfinite(remaining):
    return None
  wrap_up = taskbridge.time_share(remaining, BUDGET_MARGIN_SEC, fraction=0.4)
  if wrap_up is None:
    return None
  return max(1, int(wrap_up / 0.8))


def model_provider() -> tuple[str, dict[str, Any], dict[str, str]]:
  """Returns the Hermes provider, its config entries, and its environment.

  Returns:
    A tuple of `(provider_name, config_dict, env_dict)` for the task's model.
    `config_dict` names the model and the provider with its `TIMEOUTS`.
    `env_dict` holds the API key under `OPENAI_KEY_ENV` and, for Claude,
    the endpoint whose thinking is sent back under `NATIVE_THINKING_ENV`.
  """
  name = os.environ["MODEL_NAME"]
  # the key of the OpenAI-compatible endpoint, which `summary_route` uses too
  env = {OPENAI_KEY_ENV: os.environ.get("MODEL_API_KEY", "")}
  if os.environ.get("ANTHROPIC_BASE_URL"):
    env[NATIVE_THINKING_ENV] = os.environ["ANTHROPIC_BASE_URL"]
    config = {"model": name, "providers": {"anthropic": TIMEOUTS}}
    return "anthropic", config, env
  entry = {
      "base_url": os.environ["MODEL_BASE_URL"],
      "key_env": OPENAI_KEY_ENV,
      "api_mode": "chat_completions",
      **TIMEOUTS,
  }
  return (
      OPENAI_PROVIDER,
      {
          "model": {"default": name, "provider": OPENAI_PROVIDER},
          "providers": {OPENAI_PROVIDER: entry},
      },
      env,
  )


def summary_route() -> dict[str, Any]:
  """Builds the configuration for Hermes's context-compaction summary calls.

  Hermes summarizes older turns via a side call, but its Anthropic helper
  rejects non-Anthropic URLs (such as the evaluation gateway) and drops turns
  without summarizing. Routing compaction through the OpenAI-compatible
  endpoint (`MODEL_BASE_URL`) avoids this check. For Claude, `context_length` is
  also set explicitly so Hermes does not fall back to a smaller guess.

  Returns:
    The `auxiliary.compression` entry of `config.yaml`.
  """
  route = {
      "provider": "custom",
      "model": os.environ["MODEL_NAME"],
      # Claude tasks run through the Anthropic provider and have no
      # MODEL_BASE_URL; route compaction at ANTHROPIC_BASE_URL (the gateway)
      # so the summary call reaches the same endpoint the model uses. Any
      # other model uses the OpenAI-compatible MODEL_BASE_URL.
      "base_url": os.environ.get("MODEL_BASE_URL")
      or os.environ.get("ANTHROPIC_BASE_URL", ""),
      "key_env": OPENAI_KEY_ENV,
      "timeout": AUX_TIMEOUT_SEC,
      "no_progress_timeout": AUX_TIMEOUT_SEC,
  }
  if os.environ.get("ANTHROPIC_BASE_URL"):
    route["context_length"] = CLAUDE_CONTEXT
  return route


def _hermes_argv(query: pathlib.Path, provider: str, model_name: str) -> list[str]:
  """Builds the v1.0.8 one-shot command; run budget is config-only on this path."""
  return [
      HERMES,
      "--yolo",
      "chat",
      "--query-file",
      str(query),
      "--format",
      "stream-json",
      "--model",
      model_name,
      "--provider",
      provider,
      "--ignore-rules",
      "--source",
      "tool",
  ]


def hermes_config(
    session: taskbridge.Session,
    relay: taskbridge.Relay,
    model: dict[str, Any],
    run_budget_seconds: int | None = None,
) -> dict[str, Any]:
  """Builds the Hermes `config.yaml` dictionary for a task session.

  Args:
    session: The active task session.
    relay: The local HTTP relay for the task container.
    model: Model configuration entries from `model_provider`.
    run_budget_seconds: Optional positive per-run budget; `None` disables it.

  Returns:
    The configuration dictionary to serialize as `config.yaml`.
  """
  agent = {
      "max_turns": MAX_TURNS,
      "disabled_toolsets": DISABLED_TOOLSETS,
      "reasoning_effort": reasoning_effort(),
  }
  if type(run_budget_seconds) is int and run_budget_seconds > 0:
    agent["run_budget_seconds"] = run_budget_seconds
  return {
      **model,
      "toolsets": ["hermes-cli"],
      "agent": agent,
      "memory": {"memory_enabled": False, "user_profile_enabled": False},
      "compression": {"enabled": True, "threshold": 0.85},
      "terminal": {"backend": "task", "cwd": session.workdir, "timeout": 180},
      "delegation": {"max_iterations": DELEGATE_MAX_ITERATIONS},
      "checkpoints": {"enabled": False},
      "auxiliary": {
          "title_generation": {"enabled": False},
          "compression": summary_route(),
          "vision": {"timeout": AUX_TIMEOUT_SEC},
      },
      "curator": {"enabled": False},
      "security": {"allow_lazy_installs": False},
      "updates": {"check": False},
      "plugins": {"enabled": ["task_env"]},
      "mcp_servers": {
          s["name"]: {"url": relay.mcp_url(s["name"])}
          for s in session.mcp_servers
      },
  }


class Events:
  """Collects Hermes stream-json events and tracks the latest response text.

  The text emitted after the last tool call is stored as the session's final
  message so far, ensuring a cancelled task or an early exit still has an
  answer. The `result` event holds the final answer and token counts.
  """

  def __init__(self, session: taskbridge.Session):
    self.session, self.result, self.tail = session, {}, []

  async def on_line(self, line: bytes) -> None:
    """Processes one line of stream-json output from Hermes.

    Args:
      line: Raw line bytes read from the Hermes stdout stream.
    """
    try:
      event = json.loads(line)
    except ValueError:
      return
    kind = event.get("type") if isinstance(event, dict) else None
    if kind == "result":
      self.result = event
    elif kind in ("tool_use", "tool_result"):
      self.tail = []
    elif kind == "text" and isinstance(event.get("text"), str):
      self.tail.append(event["text"])
      self.session.final_message = (
          "".join(self.tail).strip() or self.session.final_message
      )

  @property
  def answer(self) -> str:
    """Returns the final answer text from the result event."""
    text = self.result.get("text")
    return text.strip() if isinstance(text, str) else ""


async def solve(session: taskbridge.Session) -> str:
  """Runs Hermes on the task session and returns the final answer.

  Args:
    session: The active task session.

  Returns:
    The final message produced by Hermes.
  """
  home = pathlib.Path(tempfile.mkdtemp(prefix="hermes-"))
  try:
    shutil.copytree(HERE / "task_env", home / "plugins" / "task_env")
    # Hermes otherwise spills large terminal output under its own home, while
    # its file tools read the task container. This sentinel disables that spill.
    (home / "cache").mkdir()
    (home / "cache" / "terminal-output").touch()
    query = home / "task.md"
    query.write_text(build_task_prompt(session.instruction), encoding="utf-8")
    provider, model, model_env = model_provider()
    # Set the v1.0.8 gateway's config budget. The gateway-based one-shot rejects
    # --run-budget even though the legacy parser still advertises that flag.
    budget = run_budget(session.time_left())
    async with taskbridge.Relay(session) as relay:
      (home / "config.yaml").write_text(
          json.dumps(hermes_config(session, relay, model, budget), indent=2)
      )
      # Hermes gets credentials only under the names its provider config reads.
      env = {
          k: v
          for k, v in relay.env().items()
          if not k.startswith(("OPENAI_", "MODEL_"))
      }
      env.update(
          model_env,
          **TIMEOUT_ENV,
          HERMES_HOME=str(home),
          TERMINAL_ENV="task",
          TERMINAL_CWD=session.workdir,
          TASK_WORKDIR=session.workdir,
          TASKBRIDGE_DIR=str(HERE),
          NO_COLOR="1",
          TERM="dumb",
      )
      events = Events(session)
      done = await taskbridge.run_process(
          _hermes_argv(query, provider, os.environ["MODEL_NAME"]),
          session,
          env=env,
          cwd=str(home),
          on_line=events.on_line,
          stop_before_sec=STOP_BEFORE_SEC,
          log_prefix="hermes: ",
      )
  finally:
    # Hermes v1.0.8's gateway auto-starts in its own session, outside the
    # client's process group. Stop only the gateway whose PID record proves it
    # owns this unique per-task home before removing that home.
    cleanup = asyncio.create_task(_stop_task_gateway(home))
    safe_to_remove, interrupted = await _await_cleanup(cleanup)
    if safe_to_remove:
      with contextlib.suppress(OSError):
        shutil.rmtree(home)
    else:
      print("hermes: task gateway cleanup could not verify process ownership or exit; "
            "retaining its home", file=sys.stderr, flush=True)
    if interrupted:
      raise asyncio.CancelledError
  usage = _usage_from_result(events.result.get("tokens"))
  if usage:
    await session.usage(os.environ["MODEL_NAME"], **usage)
  return (
      events.answer
      or session.final_message
      or f"hermes exited with code {done.code} without a final answer."
  )


def _usage_count(tokens: dict[str, Any], key: str) -> int | None:
  """A protocol-safe token count; never coerce booleans, strings, floats or negatives."""
  value = tokens.get(key)
  return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _usage_from_result(tokens: Any) -> dict[str, int]:
  """Builds PLE usage kwargs from verified v1.0.8 result fields.

  Hermes's `input` is already the total prompt count, including cache read and
  write tokens. The PLE protocol accepts total input, output, and cache reads;
  cache writes are already included in total input and have no separate field.
  Missing or malformed fields are omitted, and an all-zero/missing result does
  not create a usage note for a model call that cannot be substantiated.
  """
  if not isinstance(tokens, dict):
    return {}
  mapped = {
      "input_tokens": _usage_count(tokens, "input"),
      "output_tokens": _usage_count(tokens, "output"),
      "cache_read_tokens": _usage_count(tokens, "cache_read"),
  }
  if not any(value is not None and value > 0 for value in mapped.values()):
    return {}
  return {key: value for key, value in mapped.items() if value is not None}


def _proc_start_ticks(pid: int) -> int | None:
  """Linux process start-time fingerprint (the same field Hermes stores in gateway.pid)."""
  try:
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    rest = stat[stat.rfind(")") + 2 :].split()  # field 3 begins at index 0
    return int(rest[19])  # field 22: starttime
  except (OSError, ValueError, IndexError):
    return None


def _proc_is_zombie(pid: int) -> bool:
  """A zombie cannot execute or retain files, even before its parent reaps it."""
  try:
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    return stat[stat.rfind(")") + 2 :].split()[0] == "Z"
  except (OSError, IndexError):
    return False


def _gateway_record(home: pathlib.Path) -> tuple[int, int] | None:
  """Read a well-formed PID/start-time pair whose recorded home is this task home."""
  try:
    record = json.loads((home / "gateway.pid").read_text(encoding="utf-8"))
    pid, recorded_start = record.get("pid"), record.get("start_time")
    record_home = pathlib.Path(record.get("hermes_home", "")).resolve()
    if (type(pid) is int and pid > 1 and type(recorded_start) is int
        and record_home == home.resolve()):
      return pid, recorded_start
  except (OSError, ValueError, TypeError):
    pass
  return None


def _proc_is_task_gateway(home: pathlib.Path, identity: tuple[int, int]) -> bool:
  """Validate PID incarnation, detached process group, and Hermes gateway command."""
  pid, start = identity
  try:
    if _proc_start_ticks(pid) != start or os.getpgid(pid) != pid:
      return False
    argv = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    args = [part.decode("utf-8", "replace") for part in argv if part]
    return ("gateway" in args and "run" in args
            and any("hermes" in part.lower() for part in args))
  except (OSError, ProcessLookupError, PermissionError):
    return False


def _task_gateway_identity(home: pathlib.Path) -> tuple[int, int] | None:
  """Return (pid, start ticks) only for a gateway provably owned by this task home."""
  identity = _gateway_record(home)
  return identity if identity and _proc_is_task_gateway(home, identity) else None


def _same_task_gateway(home: pathlib.Path, identity: tuple[int, int]) -> bool:
  """Revalidate PID incarnation and command identity before every process-group signal."""
  return _proc_is_task_gateway(home, identity)


def _recorded_gateway_gone(pid: int, start: int) -> bool:
  """True only when the recorded PID is absent, zombie, or now has another incarnation."""
  if _proc_is_zombie(pid):
    return True
  live_start = _proc_start_ticks(pid)
  if live_start is not None:
    return live_start != start
  # Failure to inspect /proc is not proof of exit. Probe liveness and fail
  # closed on permission or other inspection errors.
  try:
    os.kill(pid, 0)
  except ProcessLookupError:
    return True
  except OSError:
    return False
  return False


async def _wait_task_gateway_exit(home: pathlib.Path, identity: tuple[int, int], seconds: float) -> bool:
  """Wait only for the recorded process incarnation to disappear, not a cmdline mismatch."""
  pid, start = identity
  deadline = time.monotonic() + seconds
  while time.monotonic() < deadline:
    if _recorded_gateway_gone(pid, start):
      return True
    if not _same_task_gateway(home, identity):
      return False  # still-live but unrecognized: ownership is ambiguous
    await asyncio.sleep(0.05)
  return _recorded_gateway_gone(pid, start)


async def _stop_task_gateway(home: pathlib.Path) -> bool:
  """Stop and reap the detached Hermes gateway for this task, never a shared owner.

  The gateway has a unique HERMES_HOME per PLE task and writes its PID,
  start-time fingerprint, command, and canonical home to gateway.pid. Require
  that identity plus its own process group before signaling. A malformed or
  unverifiable record fails closed so the home is retained rather than deleted
  while a process may still depend on it.
  """
  pid_file = home / "gateway.pid"
  if not pid_file.exists():
    # A cancellation during gateway startup can race the first PID-file write.
    for _ in range(10):
      await asyncio.sleep(0.05)
      if pid_file.exists():
        break
    else:
      # No PID record after the bounded startup grace is ambiguous: a slow
      # detached gateway may still be starting. Fail closed and keep its home.
      return False
  record = _gateway_record(home)
  if record is None:
    return False
  pid, start = record
  live_start = _proc_start_ticks(pid)
  if live_start is None:
    return _recorded_gateway_gone(pid, start)
  if live_start != start:
    return True  # PID-reused: never signal the process now using that PID
  identity = _task_gateway_identity(home)
  if identity is None:
    return False
  try:
    os.killpg(pid, signal.SIGTERM)
  except ProcessLookupError:
    return True
  if await _wait_task_gateway_exit(home, identity, 1.5):
    return True
  if _same_task_gateway(home, identity):
    with contextlib.suppress(ProcessLookupError):
      os.killpg(pid, signal.SIGKILL)
  return await _wait_task_gateway_exit(home, identity, 2.0)


async def _await_cleanup(task: asyncio.Task) -> tuple[bool, bool]:
  """Finish a bounded cleanup task even if the serving task is cancelled again."""
  interrupted = False
  while not task.done():
    try:
      await asyncio.shield(task)
    except asyncio.CancelledError:
      interrupted = True
  try:
    return bool(task.result()), interrupted
  except BaseException:
    return False, interrupted


if __name__ == "__main__":
  taskbridge.run(solve)
