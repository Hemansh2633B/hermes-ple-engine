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

"""Tests for the Hermes v1.0.8 terminal provider migration (PHASE B).

Uses mocks only: no model API calls, no real subprocess. Verifies the
`task_env` plugin imports from the current Hermes module paths and that the
`_ThreadedProcessHandle` adapter satisfies the v1.0.8 `ProcessHandle` contract
(poll/kill/wait/stdout/returncode).
"""

import os
import pathlib
import sys
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))


class FakeProviderBase:
  """Stand-in so terminal_env_provider can be imported without Hermes core."""


def _install_terminal_env_provider_stub():
  """Build a fake `agent.terminal_env_provider` module so task_env imports.

  The real Hermes module pulls in a large dependency graph; stubbing just the
  names `task_env/__init__.py` references keeps the test hermetic and fast.
  """
  mod = types.ModuleType("agent.terminal_env_provider")

  class ProcessHandle:
    """Contract mirror of v1.0.8's ProcessHandle Protocol."""

    def poll(self):
      raise NotImplementedError

    def kill(self):
      raise NotImplementedError

    def wait(self, timeout=None):
      raise NotImplementedError

    @property
    def stdout(self):
      raise NotImplementedError

    @property
    def returncode(self):
      raise NotImplementedError

  class ShellPolicy:
    def prepare(self, command, cwd):
      return command

    def accept_cwd(self, cwd):
      return True

    def close(self):
      return None

  class TerminalEnvironmentProvider:
    is_remote = True
    is_container = True

    @property
    def name(self):
      raise NotImplementedError

    @property
    def env_description(self):
      return ""

    def is_available(self):
      raise NotImplementedError

    def create_environment(self, *, cwd, timeout, task_id="default",
                           image=None, container_config=None, **kwargs):
      raise NotImplementedError

  mod.ProcessHandle = ProcessHandle
  mod.ShellPolicy = ShellPolicy
  mod.TerminalEnvironmentProvider = TerminalEnvironmentProvider
  sys.modules["agent.terminal_env_provider"] = mod
  return mod


class _TerminalBackendStubModule(types.ModuleType):
  """Fake `terminal_backends.environment` and `.environment_output` modules."""

  def __init__(self):
    super().__init__("terminal_backends.environment")

    class BaseEnvironment:
      """Minimal stand-in matching v1.0.8 BaseEnvironment's constructor surface."""

      def __init__(self, cwd, timeout, env=None, persist_env=True):
        self.cwd = cwd
        self.timeout = timeout

      def init_session(self):
        return None

      def cleanup(self):
        return None

    self.BaseEnvironment = BaseEnvironment


class TerminalProviderTests(unittest.TestCase):
  """Tests for task_env/__init__.py against the v1.0.8 backend interfaces."""

  def setUp(self):
    # Stub out the Hermes modules before importing task_env.
    self.provider_mod = _install_terminal_env_provider_stub()
    env_mod = _TerminalBackendStubModule()
    out_mod = types.ModuleType("terminal_backends.environment_output")

    class _ThreadedProcessHandle:
      """Adapter mirroring v1.0.8's _ThreadedProcessHandle."""

      def __init__(self, exec_fn, cancel_fn=None):
        self._cancel_fn = cancel_fn
        self._done = __import__("threading").Event()
        self._returncode = None
        read_fd, write_fd = os.pipe()
        self._stdout = os.fdopen(read_fd, "r", encoding="utf-8-sig",
                                 errors="replace")
        self._write_fd = write_fd

        def _worker():
          try:
            output, exit_code = exec_fn()
            self._returncode = exit_code
            try:
              os.write(self._write_fd, output.encode("utf-8", errors="replace"))
            except OSError:
              pass
          except Exception:
            self._returncode = 1
          finally:
            try:
              os.close(self._write_fd)
            except OSError:
              pass
            self._done.set()

        __import__("threading").Thread(target=_worker, daemon=True).start()

      @property
      def stdout(self):
        return self._stdout

      @property
      def returncode(self):
        return self._returncode

      def poll(self):
        return self._returncode if self._done.is_set() else None

      def kill(self):
        if self._cancel_fn:
          try:
            self._cancel_fn()
          except Exception:
            pass

      def wait(self, timeout=None):
        self._done.wait(timeout=timeout)
        return self._returncode

    out_mod._ThreadedProcessHandle = _ThreadedProcessHandle
    sys.modules["terminal_backends.environment"] = env_mod
    sys.modules["terminal_backends.environment_output"] = out_mod
    self.out_mod = out_mod

  def _import_task_env(self):
    # Remove any previously imported task_env so we get a fresh stubbed module.
    for name in list(sys.modules):
      if name == "task_env" or name.startswith("task_env."):
        del sys.modules[name]
    taskbridge_stub = types.ModuleType("taskbridge")
    taskbridge_stub.WRITE_CHUNK = 4 << 20
    taskbridge_stub.MAX_TIMEOUT_SEC = 600

    def positive_int(value, default, cap=None):
      try:
        number = float(value)
      except (TypeError, ValueError, OverflowError):
        return default
      limit = __import__("math").ceil(number) if 0 < number < __import__("math").inf else default
      return limit if cap is None else min(limit, cap)

    taskbridge_stub.positive_int = positive_int
    sys.modules["taskbridge"] = taskbridge_stub
    import task_env
    return task_env

  def test_imports_from_current_module_paths(self):
    task_env = self._import_task_env()
    # task_env imports the real names from the stubbed current module paths:
    # TerminalEnvironmentProvider from agent.terminal_env_provider,
    # BaseEnvironment from terminal_backends.environment,
    # _ThreadedProcessHandle from terminal_backends.environment_output.
    self.assertIs(
        task_env.TerminalEnvironmentProvider,
        self.provider_mod.TerminalEnvironmentProvider)
    self.assertIs(task_env.BaseEnvironment,
                  sys.modules["terminal_backends.environment"].BaseEnvironment)
    self.assertIs(task_env._ThreadedProcessHandle,
                  self.out_mod._ThreadedProcessHandle)

  def test_threaded_process_handle_contract(self):
    task_env = self._import_task_env()
    handle = task_env._ThreadedProcessHandle(lambda: ("hello\n", 0))
    code = handle.wait(timeout=5)
    self.assertEqual(code, 0)
    self.assertEqual(handle.poll(), 0)
    self.assertEqual(handle.returncode, 0)
    # stdout carries the script output.
    self.assertEqual(handle.stdout.read(), "hello\n")

  def test_threaded_process_handle_kill_invokes_cancel_fn(self):
    task_env = self._import_task_env()
    cancelled = []

    def cancel_fn():
      cancelled.append(True)

    handle = task_env._ThreadedProcessHandle(lambda: ("x\n", 0),
                                             cancel_fn=cancel_fn)
    handle.kill()
    self.assertEqual(cancelled, [True])

  def test_provider_classification_flags(self):
    task_env = self._import_task_env()
    provider = task_env.TaskEnvironmentProvider.__new__(
        task_env.TaskEnvironmentProvider)
    self.assertTrue(provider.is_remote)
    self.assertTrue(provider.is_container)

  def test_provider_name_and_env_description(self):
    task_env = self._import_task_env()
    provider = task_env.TaskEnvironmentProvider.__new__(
        task_env.TaskEnvironmentProvider)
    self.assertEqual(provider.name, "task")
    self.assertIn("task", provider.env_description.lower())

  def test_is_available_requires_task_relay_url(self):
    task_env = self._import_task_env()
    provider = task_env.TaskEnvironmentProvider.__new__(
        task_env.TaskEnvironmentProvider)
    with mock.patch.dict(os.environ, {}, clear=False):
      self.assertFalse(provider.is_available())
    with mock.patch.dict(os.environ, {"TASK_RELAY_URL": "http://127.0.0.1:1/x"},
                         clear=False):
      self.assertTrue(provider.is_available())

  def test_create_environment_uses_task_workdir(self):
    task_env = self._import_task_env()
    provider = task_env.TaskEnvironmentProvider.__new__(
        task_env.TaskEnvironmentProvider)
    with mock.patch.dict(os.environ, {"TASK_WORKDIR": "/app/task",
                                      "TASK_RELAY_URL": "http://127.0.0.1:1/x"},
                         clear=False):
      env = provider.create_environment(cwd="/host/cwd", timeout=60)
    self.assertIsInstance(env, task_env.TaskEnvironment)
    self.assertEqual(env.cwd, "/app/task")

  def test_cleanup_returns_none_no_host_resources(self):
    task_env = self._import_task_env()
    env = task_env.TaskEnvironment.__new__(task_env.TaskEnvironment)
    self.assertIsNone(env.cleanup())


if __name__ == "__main__":
  unittest.main()
