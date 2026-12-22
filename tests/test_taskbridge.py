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

"""Tests for taskbridge session protocol and process control.

No model API calls or network. Verifies session helpers and MCP policy with
mocks, plus run_process behavior against fake and real local subprocesses.
"""

import asyncio
import base64
import os
import pathlib
import sys
import tempfile
import time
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
         mock.patch.object(taskbridge.asyncio, "wait_for", fake_wait_for), \
         mock.patch.object(taskbridge.os, "killpg"):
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
        coro.close()
        raise asyncio.TimeoutError()
      return await coro

    with mock.patch.object(taskbridge.asyncio, "create_subprocess_exec",
                           new=fake_create_subprocess_exec), \
         mock.patch.object(taskbridge.asyncio, "wait_for", fake_wait_for), \
         mock.patch.object(taskbridge.os, "killpg"):
      finished = await taskbridge.run_process(["sleep", "100"], session,
                                              stop_before_sec=60)
    self.assertTrue(finished.stopped)
    self.assertEqual(finished.code, -1)

  @staticmethod
  def _pid_is_live(pid):
    try:
      fields = pathlib.Path(f"/proc/{pid}/stat").read_text().split()
      return fields[2] != "Z"
    except (OSError, IndexError):
      return False

  async def _wait_pid_gone(self, pid, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      if not self._pid_is_live(pid):
        return True
      await asyncio.sleep(0.03)
    return not self._pid_is_live(pid)

  def _real_session(self, timeout=None):
    task = {"type": "task", "instruction": "test process", "limits": {}}
    session = taskbridge.Session(FakeWebSocket([]), task)
    if timeout is not None:
      session.deadline = time.monotonic() + timeout
    return session

  async def test_real_process_normal_exit_kills_orphaned_child_group(self):
    with tempfile.TemporaryDirectory() as scratch:
      pidfile = pathlib.Path(scratch) / "child.pid"
      script = ("import pathlib,subprocess,sys; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); print('parent done')")
      started = time.monotonic()
      finished = await taskbridge.run_process(
          [sys.executable, "-c", script], self._real_session(), stop_before_sec=0
      )
      elapsed = time.monotonic() - started
      child = int(pidfile.read_text())
      self.assertEqual(finished.code, 0)
      self.assertLess(elapsed, 5, "inherited pipe must not stall group cleanup")
      self.assertTrue(await self._wait_pid_gone(child))

  async def test_real_process_cancellation_terminates_and_reaps_group(self):
    with tempfile.TemporaryDirectory() as scratch:
      pidfile = pathlib.Path(scratch) / "child.pid"
      script = ("import pathlib,subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); time.sleep(60)")
      run = asyncio.create_task(taskbridge.run_process(
          [sys.executable, "-c", script], self._real_session(), stop_before_sec=0
      ))
      for _ in range(100):
        if pidfile.exists():
          break
        await asyncio.sleep(0.02)
      self.assertTrue(pidfile.exists(), "child started before cancellation")
      child = int(pidfile.read_text())
      run.cancel()
      with self.assertRaises(asyncio.CancelledError):
        await run
      self.assertTrue(await self._wait_pid_gone(child))

  async def test_real_process_deadline_terminates_and_reaps(self):
    with tempfile.TemporaryDirectory() as scratch:
      pidfile = pathlib.Path(scratch) / "child.pid"
      script = ("import pathlib,subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); time.sleep(60)")
      finished = await taskbridge.run_process(
          [sys.executable, "-c", script], self._real_session(timeout=0.25),
          stop_before_sec=0.05,
      )
      self.assertTrue(finished.stopped)
      child = int(pidfile.read_text())
      self.assertTrue(await self._wait_pid_gone(child))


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
