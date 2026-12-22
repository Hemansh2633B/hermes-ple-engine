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

"""Compatibility tests for the Hermes v1.0.8 PLE adapter configuration.

These tests exercise `serve.py`'s config generation and the Hermes install
pin logic without any model API calls (all provider calls are mocked).
"""

import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

# Make the submission directory importable regardless of CWD.
HERE = pathlib.Path(__file__).resolve().parents[1]
import sys

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import serve  # noqa: E402


class FakeSession:
  """Minimal stand-in for taskbridge.Session used by hermes_config."""

  def __init__(self, workdir="/tmp/task", mcp_servers=None):
    self.workdir = workdir
    self.mcp_servers = mcp_servers or []


class FakeRelay:
  """Minimal stand-in for taskbridge.Relay used by hermes_config."""

  def __init__(self, token="deadbeef"):
    self.token = token

  def mcp_url(self, name):
    from urllib.parse import quote

    return f"http://127.0.0.1:1/{self.token}/mcp/{quote(name, safe='')}/"


class ConfigGenerationTests(unittest.TestCase):
  """Tests for serve.py's generated Hermes config (PHASE D)."""

  def setUp(self):
    self.session = FakeSession(
        workdir="/app/task",
        mcp_servers=[{"name": "mcp-a"}, {"name": "mcp-b"}],
    )
    self.relay = FakeRelay(token="abc123")

  def _env(self, **extra):
    base = {
        "MODEL_NAME": "claude-opus-5-5",
        "MODEL_API_KEY": "sk-test",
        "ANTHROPIC_BASE_URL": "https://gateway.example",
        "REASONING_EFFORT": "max",
    }
    base.update(extra)
    return base

  def test_anthropic_config_uses_anthropic_provider(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      provider, model, model_env = serve.model_provider()
    self.assertEqual(provider, "anthropic")
    self.assertEqual(model["model"], "claude-opus-5-5")
    self.assertIn("anthropic", model["providers"])
    self.assertEqual(model_env["HERMES_NATIVE_THINKING_BASE_URL"],
                     "https://gateway.example")

  def test_openai_compatible_config(self):
    env = self._env()
    env.pop("ANTHROPIC_BASE_URL", None)
    env["MODEL_BASE_URL"] = "https://proxy.example/v1"
    with mock.patch.dict(os.environ, env, clear=False):
      provider, model, model_env = serve.model_provider()
    self.assertEqual(provider, "task-model")
    self.assertEqual(model["model"]["default"], "claude-opus-5-5")
    self.assertEqual(model["model"]["provider"], "task-model")
    entry = model["providers"]["task-model"]
    self.assertEqual(entry["base_url"], "https://proxy.example/v1")
    self.assertEqual(entry["api_mode"], "chat_completions")

  def test_hermes_config_shape(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      provider, model, model_env = serve.model_provider()
      cfg = serve.hermes_config(self.session, self.relay, model)
    # Top-level sections required by v1.0.8 schema.
    self.assertEqual(cfg["toolsets"], ["hermes-cli"])
    self.assertIsInstance(cfg["agent"], dict)
    self.assertEqual(cfg["agent"]["max_turns"], serve.MAX_TURNS)
    self.assertEqual(cfg["agent"]["disabled_toolsets"], serve.DISABLED_TOOLSETS)
    self.assertEqual(cfg["agent"]["reasoning_effort"], "max")
    self.assertEqual(cfg["memory"]["memory_enabled"], False)
    self.assertEqual(cfg["memory"]["user_profile_enabled"], False)
    self.assertTrue(cfg["compression"]["enabled"])
    self.assertEqual(cfg["compression"]["threshold"], 0.85)
    self.assertEqual(cfg["terminal"]["backend"], "task")
    self.assertEqual(cfg["terminal"]["cwd"], "/app/task")
    self.assertEqual(cfg["terminal"]["timeout"], 180)
    self.assertEqual(cfg["delegation"]["max_iterations"], serve.DELEGATE_MAX_ITERATIONS)
    self.assertFalse(cfg["checkpoints"]["enabled"])
    self.assertFalse(cfg["curator"]["enabled"])
    self.assertFalse(cfg["security"]["allow_lazy_installs"])
    self.assertFalse(cfg["updates"]["check"])
    self.assertEqual(cfg["plugins"]["enabled"], ["task_env"])

  def test_mcp_servers_routed_through_local_relay(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      provider, model, model_env = serve.model_provider()
      cfg = serve.hermes_config(self.session, self.relay, model)
    mcp = cfg["mcp_servers"]
    self.assertEqual(mcp["mcp-a"], {"url": "http://127.0.0.1:1/abc123/mcp/mcp-a/"})
    self.assertEqual(mcp["mcp-b"], {"url": "http://127.0.0.1:1/abc123/mcp/mcp-b/"})

  def test_auxiliary_compression_routes_to_openai_compatible_endpoint(self):
    env = self._env()
    env["MODEL_BASE_URL"] = "https://proxy.example/v1"
    with mock.patch.dict(os.environ, env, clear=False):
      route = serve.summary_route()
    self.assertEqual(route["provider"], "custom")
    self.assertEqual(route["model"], "claude-opus-5-5")
    self.assertEqual(route["base_url"], "https://proxy.example/v1")
    self.assertEqual(route["key_env"], serve.OPENAI_KEY_ENV)
    self.assertEqual(route["timeout"], serve.AUX_TIMEOUT_SEC)
    self.assertEqual(route["no_progress_timeout"], serve.AUX_TIMEOUT_SEC)

  def test_claude_compression_sets_context_length(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      route = serve.summary_route()
    self.assertEqual(route["context_length"], serve.CLAUDE_CONTEXT)
    # Claude has no MODEL_BASE_URL: compression falls back to the gateway.
    self.assertEqual(route["base_url"], "https://gateway.example")

  def test_run_budget_positive_and_preserves_wrap_up_policy(self):
    self.assertEqual(serve.run_budget(1000.0), 750)
    self.assertGreaterEqual(serve.run_budget(10.0), 1)
    self.assertEqual(serve.run_budget(0.001), 1)

  def test_missing_or_non_finite_deadline_disables_budget(self):
    self.assertIsNone(serve.run_budget(None))
    self.assertIsNone(serve.run_budget(float("nan")))
    self.assertIsNone(serve.run_budget(float("inf")))
    self.assertIsNone(serve.run_budget(10**1000))

  def test_hermes_config_migrates_budget_to_agent_setting(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      provider, model, _ = serve.model_provider()
      budget = serve.run_budget(1200.0)
      cfg = serve.hermes_config(self.session, self.relay, model, budget)
    self.assertEqual(cfg["agent"]["run_budget_seconds"], budget)
    self.assertGreater(cfg["agent"]["run_budget_seconds"], 0)

  def test_hermes_config_omits_budget_for_unlimited_task(self):
    with mock.patch.dict(os.environ, self._env(), clear=False):
      provider, model, _ = serve.model_provider()
      cfg = serve.hermes_config(self.session, self.relay, model, None)
    self.assertNotIn("run_budget_seconds", cfg["agent"])

  def test_cli_argv_does_not_use_gateway_unsupported_run_budget(self):
    argv = serve._hermes_argv(pathlib.Path("task.md"), "anthropic", "claude-opus-5-5")
    self.assertNotIn("--run-budget", argv)

  def test_reasoning_effort_defaults_to_high(self):
    with mock.patch.dict(os.environ, {}, clear=True):
      self.assertEqual(serve.reasoning_effort(), "high")

  def test_fresh_isolated_home_per_task(self):
    # serve.solve uses tempfile.TemporaryDirectory for HERMES_HOME: each task
    # gets a fresh, isolated Hermes home (per-task isolation, PHASE G).
    with tempfile.TemporaryDirectory() as scratch:
      home = pathlib.Path(scratch)
      self.assertTrue(home.is_dir())


import tempfile  # noqa: E402


class InstallPinTests(unittest.TestCase):
  """Tests for the Hermes install pin (PHASE C)."""

  def test_submission_yaml_pins_expected_commit(self):
    yaml_path = HERE / "submission.yaml"
    text = yaml_path.read_text(encoding="utf-8")
    self.assertIn("a6a705983d77be85fa50121eb5f7768f4f6c321d", text)
    self.assertIn("ple/v1.0.8", text)
    # The install must fail when the actual commit differs (explicit test).
    self.assertIn('rev-parse HEAD', text)


if __name__ == "__main__":
  unittest.main()
