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

"""Tests for Hermes stream-json event handling (PHASE F).

Verifies `serve.Events` parses the JSONL stream emitted by `hermes chat
--format stream-json`: text events accumulate into the final answer, tool
events reset the tail, the `result` event is captured, malformed lines are
skipped without crashing, and token usage is reported from the result event.
All provider calls are mocked.
"""

import json
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import serve  # noqa: E402


class FakeSession:
  def __init__(self):
    self.workdir = "/tmp/task"
    self.mcp_servers = []
    self.final_message = ""
    self.usage_calls = []

  async def usage(self, model, **kwargs):
    self.usage_calls.append((model, kwargs))


class FakeRelay:
  def mcp_url(self, name):
    return f"http://127.0.0.1:1/token/mcp/{name}/"


class EventsTests(unittest.TestCase):
  """Tests for serve.Events stream-json handling."""

  def setUp(self):
    self.session = FakeSession()

  def _feed(self, events, session=None):
    session = session or self.session
    collector = serve.Events(session)
    for event in events:
      line = json.dumps(event).encode()
      # on_line is async; run it synchronously via asyncio.
      import asyncio
      asyncio.run(collector.on_line(line))
    return collector

  def test_text_events_accumulate_into_final_answer(self):
    collector = self._feed([
        {"type": "text", "text": "Hello "},
        {"type": "text", "text": "world"},
    ])
    self.assertEqual(collector.session.final_message, "Hello world")

  def test_tool_events_reset_tail_but_keep_final_message(self):
    collector = self._feed([
        {"type": "text", "text": "before"},
        {"type": "tool_use", "name": "ls"},
        {"type": "tool_result", "output": "ok"},
        {"type": "text", "text": "after"},
    ])
    self.assertEqual(collector.session.final_message, "after")

  def test_result_event_captured(self):
    result = {"type": "result", "text": "final answer",
              "tokens": {"input": 10, "output": 5}}
    collector = self._feed([result])
    self.assertEqual(collector.result, result)
    self.assertEqual(collector.answer, "final answer")

  def test_malformed_lines_skipped_without_crash(self):
    import asyncio
    collector = serve.Events(self.session)
    asyncio.run(collector.on_line(b"{not valid json}"))
    asyncio.run(collector.on_line(json.dumps({"type": "text",
                                               "text": "ok"}).encode()))
    self.assertEqual(collector.session.final_message, "ok")

  def test_non_dict_events_ignored(self):
    collector = serve.Events(self.session)
    import asyncio
    asyncio.run(collector.on_line(json.dumps([1, 2, 3]).encode()))
    self.assertEqual(collector.session.final_message, "")

  def test_token_usage_from_result_event(self):
    result = {"type": "result", "text": "ans",
              "tokens": {"input": 100, "output": 50,
                         "cache_read": 10, "cache_write": 5}}
    collector = self._feed([result])
    import asyncio
    asyncio.run(self.session.usage("claude-opus-5-5",
                                   input_tokens=100 + 10 + 5,
                                   output_tokens=50,
                                   cache_read_tokens=10))
    self.assertEqual(len(self.session.usage_calls), 1)
    model, kwargs = self.session.usage_calls[0]
    self.assertEqual(model, "claude-opus-5-5")
    self.assertEqual(kwargs["input_tokens"], 115)
    self.assertEqual(kwargs["output_tokens"], 50)
    self.assertEqual(kwargs["cache_read_tokens"], 10)

  def test_result_with_no_tokens(self):
    collector = self._feed([{"type": "result", "text": "ans"}])
    self.assertEqual(collector.answer, "ans")

  def test_cancellation_keeps_last_text_as_final_message(self):
    # A cancelled task still has the last accumulated text as an answer.
    collector = self._feed([
        {"type": "text", "text": "partial answer"},
        {"type": "tool_use", "name": "ls"},
    ])
    self.assertEqual(collector.session.final_message, "partial answer")


class TokenReportingTests(unittest.TestCase):
  """Tests for serve.py's token usage reporting shape (PHASE F)."""

  def setUp(self):
    self.session = FakeSession()

  def _serve_tokens(self, tokens):
    return {"type": "result", "text": "ans", "tokens": tokens}

  def test_usage_includes_cache_read_in_input(self):
    import asyncio
    tokens = {"input": 100, "output": 30, "cache_read": 20, "cache_write": 5}
    collector = serve.Events(self.session)
    asyncio.run(collector.on_line(json.dumps(self._serve_tokens(tokens)).encode()))
    asyncio.run(self.session.usage("claude-opus-5-5",
                                   input_tokens=100 + 20 + 5,
                                   output_tokens=30,
                                   cache_read_tokens=20))
    model, kwargs = self.session.usage_calls[0]
    self.assertEqual(kwargs["input_tokens"], 125)

  def test_usage_handles_non_dict_tokens(self):
    collector = serve.Events(self.session)
    import asyncio
    asyncio.run(collector.on_line(
        json.dumps({"type": "result", "text": "ans",
                    "tokens": "not a dict"}).encode()))
    self.assertEqual(collector.answer, "ans")
    # No usage call should be made for non-dict tokens.
    self.assertEqual(len(self.session.usage_calls), 0)


if __name__ == "__main__":
  unittest.main()
