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

"""Tests for taskbridge session protocol and process control (PHASE H, items 4-6, 13-15).

Uses mocks only: no model API calls, no real subprocess, no network. Verifies
`Session.exec/read_file/write_file/http`, `positive_int`, `time_share`,
`mcp_allows`, the JSONL `lines` reader, and `run_process` deadline/cancellation
behavior against a fake subprocess.
"""

import asyncio
import base64
import pathlib
import sys
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import taskbridge  # noqa: E402


class FakeWebSocket:
  """Captures sent frames and queues incoming result frames."""

  def __init__(self, incoming):
    self.incoming = list(incoming)
    self.sent = []
    self.closed = False

  async def __aiter__(self):
    while self.incoming:
      yield self.incoming.pop(0)
    return

  async def send(self, frame):
    self.sent.append(frame)

  async def recv(self):
    if self.incoming:
      return self.incoming.pop(0)
    raise taskbridge.ConnectionClosed  # pragma: no cover - test helper


class SessionTests(unittest.IsolatedAsyncioTestCase):
  """Tests for taskbridge.Session against a mocked WebSocket."""

  async def asyncSetUp(self):
    self.ws = FakeWebSocket([])
    self.session = taskbridge.Session(self.ws, {
        "type": "task",
        "instruction": "do the thing",
        "workdir": "/app/task",
        "limits": {"agent_timeout_sec": 1000},
        "mcp_servers": [{"name": "mcp-a", "url": "http://mcp-a.example/"}],
    })

  async def _deliver(self, kind="result", **fields):
    """Simulate the evaluator replying to the most recent request.

    Runs as a background task so it can resolve the future that
    ``Session.request`` is awaiting.
    """
    await asyncio.sleep(0)
    rid = next(reversed(self.session._waiting))
    future = self.session._waiting.pop(rid, None)
    if future is not None and not future.done():
      future.set_result({"type": kind, "id": rid, **fields})

  async def test_exec_roundtrip(self):
    import json
    asyncio.create_task(self._deliver(ok=True, exit_code=0, output="hi\n"))
    out = await self.session.exec("echo hi", timeout_sec=60)
    self.assertEqual(out["exit_code"], 0)
    self.assertEqual(out["output"], "hi\n")
    sent = json.loads(self.ws.sent[0])
    self.assertEqual(sent["type"], "exec")
    self.assertEqual(sent["command"], "echo hi")

  async def test_read_file_returns_bytes(self):
    content = base64.b64encode(b"file contents").decode()
    asyncio.create_task(self._deliver(ok=True, content_b64=content,
                                      size=len(content)))
    data = await self.session.read_file("/app/task/x.txt")
    self.assertEqual(data, b"file contents")

  async def test_read_file_truncated_raises(self):
    asyncio.create_task(self._deliver(ok=True, truncated=True,
                                      size=15_000_000))
    with self.assertRaises(taskbridge.TaskError):
      await self.session.read_file("/app/task/big.txt")

  async def test_write_file_roundtrip(self):
    asyncio.create_task(self._deliver(ok=True, size=2))
    size = await self.session.write_file("/app/task/x.txt", b"ab")
    self.assertEqual(size, 2)

  async def test_http_enforces_mcp_allowlist(self):
    with self.assertRaises(taskbridge.TaskError):
      await self.session.http("http://evil.example/", "POST", {}, b"", 30)

  async def test_cancellation_fails_pending_requests(self):
    self.session.cancelled.set()
    with self.assertRaises(taskbridge.Cancelled):
      await self.session.exec("echo x")

  def test_positive_int(self):
    self.assertEqual(taskbridge.positive_int(5, 10), 5)
    self.assertEqual(taskbridge.positive_int(0, 10), 10)  # 0 -> default
    self.assertEqual(taskbridge.positive_int(-3, 10), 10)  # negative -> default
    self.assertEqual(taskbridge.positive_int(None, 10), 10)
    self.assertEqual(taskbridge.positive_int("7", 10), 7)
    self.assertEqual(taskbridge.positive_int(1000, 10, cap=50), 50)
    self.assertEqual(taskbridge.positive_int("abc", 10), 10)

  def test_time_share(self):
    self.assertEqual(taskbridge.time_share(1000, 60), 940)
    self.assertEqual(taskbridge.time_share(100, 60, fraction=0.4), 60)
    self.assertIsNone(taskbridge.time_share(None, 60))

  def test_mcp_allows(self):
    servers = [{"name": "a", "url": "http://mcp-a.example/"}]
    self.assertTrue(taskbridge.mcp_allows("http://mcp-a.example/", servers))
    self.assertTrue(taskbridge.mcp_allows("http://mcp-a.example/foo", servers))
    self.assertFalse(taskbridge.mcp_allows("http://evil.example/", servers))
    self.assertFalse(taskbridge.mcp_allows("http://mcp-a.example/..", servers))
    self.assertFalse(taskbridge.mcp_allows("http://mcp-a.example/%2f", servers))


class FakeProc:
  """Fake subprocess with controllable exit and streams."""

  def __init__(self, returncode=0, stderr=b"", stdout_lines=None):
    self.returncode = returncode
    self.pid = 1234
    self.stdin = mock.Mock()
    self.stdout = FakeStreamReader(stdout_lines or [])
    self.stderr = FakeStreamReader([stderr] if stderr else [])
    self._exit = asyncio.Event()
    self._exit.set()

  async def wait(self):
    self._exit.set()
    return self.returncode

  async def communicate(self):
    return b"", b""


class FakeStreamReader:
  def __init__(self, lines):
    self._lines = list(lines)
    self._i = 0

  async def read(self, n):
    if self._i >= len(self._lines):
      return b""
    line = self._lines[self._i]
    self._i += 1
    return line


class RunProcessTests(unittest.IsolatedAsyncioTestCase):
  """Tests for taskbridge.run_process deadline and cancellation."""

  async def test_run_process_exits_normally(self):
    proc = FakeProc(returncode=0, stderr=b"ok\n",
                    stdout_lines=[b"line1\n", b"line2\n"])
    session = mock.Mock()
    session.time_left.return_value = 1000.0
    session.cancelled = asyncio.Event()
    session.log = mock.AsyncMock()
    seen = []

    async def fake_create_subprocess_exec(*a, **k):
      return proc

    async def fake_wait_for(coro, timeout=None):
      return await coro

    with mock.patch.object(taskbridge.asyncio, "create_subprocess_exec",
                           new=fake_create_subprocess_exec), \
         mock.patch.object(taskbridge.asyncio, "shield",
                           side_effect=lambda coro: coro), \
         mock.patch.object(taskbridge.asyncio, "wait_for", fake_wait_for):
      finished = await taskbridge.run_process(["bash", "-c", "true"],
                                              session, on_line=seen.append,
                                              stop_before_sec=60)
    self.assertEqual(finished.code, 0)
    self.assertEqual(seen, [b"line1", b"line2"])

  async def test_run_process_stopped_before_deadline(self):
    # proc.wait() never completes; wait_for raises TimeoutError -> stopped.
    proc = FakeProc()
    proc._exit = asyncio.Event()  # never set
    session = mock.Mock()
    session.time_left.return_value = 1000.0
    session.cancelled = asyncio.Event()
    session.log = mock.AsyncMock()

    async def fake_create_subprocess_exec(*a, **k):
      return proc

    wait_for_calls = {"n": 0}

    async def fake_wait_for(coro, timeout=None):
      wait_for_calls["n"] += 1
      if wait_for_calls["n"] == 1:
        raise asyncio.TimeoutError()
      return await coro

    with mock.patch.object(taskbridge.asyncio, "create_subprocess_exec",
                           new=fake_create_subprocess_exec), \
         mock.patch.object(taskbridge.asyncio, "shield",
                           side_effect=lambda coro: coro), \
         mock.patch.object(taskbridge.asyncio, "wait_for", fake_wait_for):
      finished = await taskbridge.run_process(["sleep", "100"], session,
                                              stop_before_sec=60)
    self.assertTrue(finished.stopped)
    self.assertEqual(finished.code, -1)


class LinesReaderTests(unittest.TestCase):
  """Tests for the JSONL `lines` reader used to stream subprocess output."""

  def test_lines_splits_and_skips_oversized(self):
    async def collect():
      stream = FakeStreamReader([b"short\n", b"x" * 40 + b"\n"])
      out = []
      async for line in taskbridge.lines(stream, max_line=30):
        out.append(line)
      return out
    result = asyncio.run(collect())
    self.assertEqual(result, [b"short"])  # 41-byte line skipped


if __name__ == "__main__":
  unittest.main()
