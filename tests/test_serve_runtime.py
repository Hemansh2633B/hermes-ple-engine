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

"""Mocked integration tests through serve.solve (no Hermes process/model endpoint)."""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
  sys.path.insert(0, str(HERE))

import serve  # noqa: E402
import taskbridge  # noqa: E402


class FakeSession:
  def __init__(self, left):
    self.instruction = "Write a small test file."
    self.workdir = "/app"
    self.mcp_servers = []
    self.final_message = ""
    self._left = left
    self.usage_calls = []
    self.logs = []

  def time_left(self):
    return self._left

  async def usage(self, model, **kwargs):
    self.usage_calls.append((model, kwargs))

  async def log(self, text):
    self.logs.append(text)


class TaskPromptTests(unittest.TestCase):
  def test_execution_guidance_preserves_original_instruction_exactly(self):
    instruction = "Keep dimensions exact.\nCreate the required workbook."
    prompt = serve.build_task_prompt(instruction)
    self.assertIn("hard constraints", prompt)
    self.assertIn("independently check", prompt)
    self.assertTrue(prompt.endswith(
        "--- Original task instructions (authoritative) ---\n" + instruction
    ))

  def test_rejects_non_string_task_instructions(self):
    with self.assertRaises(TypeError):
      serve.build_task_prompt(None)


class SolveIntegrationTests(unittest.IsolatedAsyncioTestCase):
  """The `run_process` boundary is mocked; solve/config/relay/usage paths are real."""

  def setUp(self):
    self.env = mock.patch.dict(os.environ, {
        "MODEL_NAME": "claude-opus-5-5",
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:4010",
        "MODEL_API_KEY": "test-key-not-a-credential",
    }, clear=False)
    self.env.start()
    self.addCleanup(self.env.stop)

  async def _solve(self, left, tokens):
    session = FakeSession(left)
    captured = {}

    async def fake_run_process(argv, actual_session, **kwargs):
      captured["argv"] = argv
      query_path = pathlib.Path(argv[argv.index("--query-file") + 1])
      captured["query"] = query_path.read_text(encoding="utf-8")
      captured["env"] = kwargs["env"]
      captured["config"] = json.loads(
          (pathlib.Path(kwargs["env"]["HERMES_HOME"]) / "config.yaml").read_text()
      )
      captured["home"] = pathlib.Path(kwargs["env"]["HERMES_HOME"])
      # This line simulates the pinned runtime's stream-json result at the
      # process boundary; it is not a live Hermes process or a model request.
      event = {"type": "result", "text": "done", "tokens": tokens}
      await kwargs["on_line"](json.dumps(event).encode())
      return taskbridge.Finished(0, "")

    with mock.patch.object(serve, "model_provider", return_value=(
        "anthropic", {"model": "claude-opus-5-5", "providers": {"anthropic": {}}},
        {"ANTHROPIC_API_KEY": "test-key-not-a-credential"},
    )), mock.patch.object(taskbridge, "run_process", new=fake_run_process), \
         mock.patch.object(serve, "_stop_task_gateway", new=mock.AsyncMock(return_value=True)):
      answer = await serve.solve(session)
    return answer, session, captured

  async def test_solve_wraps_but_preserves_the_original_task(self):
    answer, _, captured = await self._solve(None, {"input": 10, "output": 2})
    self.assertEqual(answer, "done")
    self.assertTrue(captured["query"].startswith(serve.PLE_TASK_GUIDANCE))
    self.assertTrue(captured["query"].endswith(
        "--- Original task instructions (authoritative) ---\nWrite a small test file."
    ))

  async def test_solve_configures_pinned_gateway_budget_without_cli_flag(self):
    left = 1200.0
    answer, _, captured = await self._solve(left, {
        "input": 10_414, "output": 210, "cache_read": 5_000, "cache_write": 344,
    })
    self.assertEqual(answer, "done")
    self.assertEqual(captured["config"]["agent"]["run_budget_seconds"], serve.run_budget(left))
    self.assertGreater(captured["config"]["agent"]["run_budget_seconds"], 0)
    self.assertNotIn("--run-budget", captured["argv"])
    self.assertFalse(captured["home"].exists())

  async def test_solve_without_deadline_omits_budget_and_keeps_config_valid(self):
    answer, _, captured = await self._solve(None, {"input": 10, "output": 2})
    self.assertEqual(answer, "done")
    self.assertNotIn("run_budget_seconds", captured["config"]["agent"])
    self.assertNotIn("--run-budget", captured["argv"])
    self.assertFalse(captured["home"].exists())

  async def test_solve_short_deadline_uses_positive_budget(self):
    answer, _, captured = await self._solve(0.01, {"input": 10, "output": 2})
    self.assertEqual(answer, "done")
    self.assertEqual(captured["config"]["agent"]["run_budget_seconds"], 1)

  async def test_solve_reports_total_input_and_cache_read_once(self):
    answer, session, _ = await self._solve(1200, {
        "input": 10_414, "output": 210, "cache_read": 5_000, "cache_write": 344,
    })
    self.assertEqual(answer, "done")
    self.assertEqual(len(session.usage_calls), 1)
    model, usage = session.usage_calls[0]
    self.assertEqual(model, "claude-opus-5-5")
    self.assertEqual(usage, {
        "input_tokens": 10_414,
        "output_tokens": 210,
        "cache_read_tokens": 5_000,
    })

  async def test_solve_skips_usage_when_result_has_no_verified_counts(self):
    _, session, _ = await self._solve(1200, {
        "input": "10414", "output": -2, "cache_read": True, "cache_write": 344,
    })
    self.assertEqual(session.usage_calls, [])


class UsageShapeTests(unittest.TestCase):
  def test_known_fields_are_kept_without_cache_addition(self):
    self.assertEqual(serve._usage_from_result({
        "input": 10_414, "output": 210, "cache_read": 5_000, "cache_write": 344,
    }), {
        "input_tokens": 10_414,
        "output_tokens": 210,
        "cache_read_tokens": 5_000,
    })

  def test_missing_malformed_negative_and_non_integer_fields_are_omitted(self):
    self.assertEqual(serve._usage_from_result({
        "input": None, "output": 9.5, "cache_read": -1, "cache_write": "bad",
    }), {})
    self.assertEqual(serve._usage_from_result({"input": True, "output": 5}), {
        "output_tokens": 5,
    })
    self.assertEqual(serve._usage_from_result({"input": 0, "output": 0}), {})
    self.assertEqual(serve._usage_from_result("not a mapping"), {})
    self.assertEqual(serve._usage_from_result({"input": 2**53, "output": 5}), {
        "output_tokens": 5,
    })


class TaskGatewayCleanupTests(unittest.IsolatedAsyncioTestCase):
  """Signal only a detached gateway matching the unique task home's PID record."""

  async def test_verified_gateway_process_group_is_terminated(self):
    if not pathlib.Path("/proc/self/stat").exists():
      self.skipTest("the pinned PLE runtime is Linux")
    with tempfile.TemporaryDirectory(prefix="hermes-gateway-test-") as scratch:
      home = pathlib.Path(scratch)
      gateway = subprocess.Popen(
          [sys.executable, "-c", "import time; time.sleep(60)",
           "gateway", "run", str(home)],
          start_new_session=True,
          stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL,
      )
      try:
        for _ in range(100):
          start = serve._proc_start_ticks(gateway.pid)
          if start is not None:
            break
          await asyncio.sleep(0.01)
        self.assertIsNotNone(start)
        (home / "gateway.pid").write_text(json.dumps({
            "pid": gateway.pid,
            "start_time": start,
            "hermes_home": str(home.resolve()),
            "argv": ["hermes", "gateway", "run"],
        }))
        self.assertEqual(serve._task_gateway_identity(home), (gateway.pid, start))
        self.assertTrue(await serve._stop_task_gateway(home))
        self.assertIsNotNone(gateway.poll())
      finally:
        if gateway.poll() is None:
          gateway.kill()
        gateway.wait(timeout=3)

  async def test_missing_pid_record_is_ambiguous_and_retains_home(self):
    with tempfile.TemporaryDirectory(prefix="hermes-gateway-test-") as scratch:
      self.assertFalse(await serve._stop_task_gateway(pathlib.Path(scratch)))

  async def test_unverified_or_foreign_gateway_record_is_not_signalled(self):
    if not pathlib.Path("/proc/self/stat").exists():
      self.skipTest("the pinned PLE runtime is Linux")
    with tempfile.TemporaryDirectory(prefix="hermes-gateway-test-") as scratch:
      home = pathlib.Path(scratch)
      unrelated = subprocess.Popen(
          [sys.executable, "-c", "import time; time.sleep(60)"],
          start_new_session=True,
          stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL,
      )
      try:
        start = serve._proc_start_ticks(unrelated.pid)
        (home / "gateway.pid").write_text(json.dumps({
            "pid": unrelated.pid,
            "start_time": start,
            "hermes_home": str(pathlib.Path(scratch).parent / "some-other-home"),
            "argv": ["hermes", "gateway", "run"],
        }))
        self.assertFalse(await serve._stop_task_gateway(home))
        self.assertIsNone(unrelated.poll())
      finally:
        unrelated.terminate()
        unrelated.wait(timeout=3)


if __name__ == "__main__":
  unittest.main()
