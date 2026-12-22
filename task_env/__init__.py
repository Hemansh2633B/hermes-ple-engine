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

"""Hermes terminal backend that executes commands in the PLE task container.

Routes every command through the harness's local relay (TASK_RELAY_URL).
Hermes file tools use the configured terminal backend, so their filesystem
operations target the same task container as shell commands.
"""

import base64
import json
import os
import pathlib
import shlex
import sys
from typing import Any
import urllib.request
import uuid

# Hermes v1.0.8 moved the terminal backend implementation out of the
# legacy tools.environments package. Keep imports on the current module paths.
from agent.terminal_env_provider import TerminalEnvironmentProvider
from terminal_backends.environment import BaseEnvironment
from terminal_backends.environment_output import _ThreadedProcessHandle

# taskbridge.py lives in the submission directory. serve.py passes that
# directory explicitly; append it so it cannot shadow Hermes modules.
sys.path.append(
    os.environ.get("TASKBRIDGE_DIR")
    or str(pathlib.Path(__file__).resolve().parents[1])
)
import taskbridge  # pylint: disable=g-import-not-at-top,g-bad-import-order

# Output up to this size comes back inline. Larger output is retrieved using
# the task container's read_file endpoint.
INLINE_BYTES = 33_000
# Linux limits a single argument; stage oversized commands in a task-side file.
ARG_BYTES = 100_000
LARGE = "__task_output_in_file__"
# Relay requests are local; do not route them through an inherited HTTP proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post(route: str, fields: dict[str, Any], timeout: float) -> dict[str, Any]:
  """Send a JSON POST request to the local task relay."""
  request = urllib.request.Request(
      f"{os.environ['TASK_RELAY_URL']}/{route}",
      data=json.dumps(fields).encode(),
      method="POST",
      headers={"Content-Type": "application/json"},
  )
  with _OPENER.open(request, timeout=timeout) as response:
    return json.loads(response.read())


def _upload(path: str, data: bytes) -> None:
  """Write bytes to the task container in protocol-sized chunks."""
  for start in range(0, max(len(data), 1), taskbridge.WRITE_CHUNK):
    done = _post(
        "write_file",
        {
            "path": path,
            "append": start > 0,
            "content_b64": base64.b64encode(
                data[start : start + taskbridge.WRITE_CHUNK]
            ).decode(),
        },
        120,
    )
    if not done.get("ok"):
      raise OSError(done.get("error"))


def _run(
    command: str, stdin: bytes | None, timeout: int, login: bool
) -> tuple[str, int]:
  """Execute a bounded command inside the PLE task container."""
  tag = uuid.uuid4().hex
  out, inp, src = (
      f"/tmp/.task-out-{tag}",
      f"/tmp/.task-in-{tag}",
      f"/tmp/.task-cmd-{tag}",
  )
  shell = "bash -l" if login else "bash"
  try:
    call = f"{shell} -c {shlex.quote(command)}"
    if len(call.encode("utf-8", "surrogateescape")) > ARG_BYTES:
      _upload(src, command.encode("utf-8", "surrogateescape"))
      call = f"{shell} {src}"
    if stdin is not None:
      _upload(inp, stdin)
      call += f" < {inp}"

    script = (
        f"{call} > {out} 2>&1; status=$?; rm -f {inp} {src}; "
        f"if [ ! -f {out} ]; then "
        f"echo '[the output could not be kept in {out}: is /tmp full or "
        "read-only?]'; "
        f'elif [ "$(stat -c %s {out} 2>/dev/null || echo 0)" -le {INLINE_BYTES}'
        f" ]; then cat {out}; rm -f {out}; "
        f"else echo {LARGE}; fi; exit $status"
    )
    result = _post(
        "exec", {"command": script, "timeout_sec": timeout}, timeout + 60
    )
    if not result.get("ok", True):
      return f"error: {result.get('error')}", 1

    output = result.get("output") or ""
    if output.strip() == LARGE or result.get("timed_out"):
      got = _post("read_file", {"path": out}, 120)
      if got.get("ok"):
        output = base64.b64decode(got["content_b64"]).decode(
            "utf-8", "replace"
        )
        if got.get("truncated"):
          output += (
              f"\n[output cut: {got.get('size')} bytes in all, "
              "the first 10 MB shown]"
          )
      elif output.strip() == LARGE:
        output = (
            "[the output was too long to show inline and could not be read "
            f"back: {got.get('error')}]"
        )
      _post(
          "exec",
          {"command": f"rm -f {out} {inp} {src}", "timeout_sec": 30},
          90,
      )
    return output, int(result.get("exit_code", 1))
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return f"the task container could not be reached: {exc}", 1


class TaskEnvironment(BaseEnvironment):
  """Hermes v1.0.8 terminal environment backed by the PLE relay."""

  def __init__(self, cwd: str, timeout: int):
    super().__init__(cwd=cwd, timeout=timeout)
    self.init_session()

  def _run_bash(
      self, cmd_string, *, login=False, timeout=120, stdin_data=None
  ):
    """Run the command on a background thread while Hermes consumes output."""
    stdin = (
        None
        if stdin_data is None
        else stdin_data.encode("utf-8", "surrogateescape")
    )
    limit = taskbridge.positive_int(timeout, 120, taskbridge.MAX_TIMEOUT_SEC)
    return _ThreadedProcessHandle(
        lambda: _run(cmd_string, stdin, limit, login)
    )

  def cleanup(self):
    """No host-side resources are owned by this environment."""
    return None


class TaskEnvironmentProvider(TerminalEnvironmentProvider):
  """Register the PLE task container as Hermes's `task` terminal backend."""

  is_remote = True
  is_container = True

  @property
  def name(self) -> str:
    return "task"

  @property
  def env_description(self) -> str:
    return "the PLE task's Linux container (no internet access)"

  def is_available(self) -> bool:
    return bool(os.environ.get("TASK_RELAY_URL"))

  def create_environment(
      self,
      *,
      cwd,
      timeout,
      task_id="default",
      image=None,
      container_config=None,
      **kwargs,
  ):
    del task_id, image, container_config, kwargs
    return TaskEnvironment(
        cwd=os.environ.get("TASK_WORKDIR") or cwd, timeout=timeout
    )


def register(ctx):
  """Register the PLE task terminal provider with the Hermes plugin context."""
  ctx.register_terminal_environment_provider(TaskEnvironmentProvider())
