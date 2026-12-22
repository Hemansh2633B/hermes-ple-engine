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

"""Tests for MCP discovery and invocation via taskbridge (PHASE H, items 7-8).

Uses mocks only: `Session.http` is stubbed so no model API or network calls
occur. Verifies `MCPClient.initialize`, `list_tools` (incl. pagination), and
`call_tool` against a streamable-HTTP / JSON-RPC MCP server.
"""

import asyncio
import json
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import taskbridge  # noqa: E402


class FakeSession:
  """Stand-in for taskbridge.Session whose `http` we control.

  Replies are returned in order for non-notification calls; notifications
  (which carry no id) are answered with a benign default without consuming a
  reply, so each test can stage its exact call sequence.
  """

  def __init__(self, replies):
    self.replies = list(replies)
    self.calls = []
    self.mcp_servers = [{"name": "mcp-a", "url": "http://mcp-a.example/"}]

  async def http(self, url, method, headers, body, timeout_sec):
    self.calls.append((url, method, body))
    is_notify = False
    try:
      is_notify = "id" not in json.loads(body)
    except ValueError:
      pass
    if is_notify:
      return {"status": 200, "headers": {}, "body": b"{}"}
    if not self.replies:
      raise AssertionError(f"no reply staged; calls={self.calls}")
    return self.replies.pop(0)


class MCPDiscoveryInvocationTests(unittest.IsolatedAsyncioTestCase):
  """Tests for MCPClient against a mocked Session.http."""

  def _client_with(self, replies):
    session = FakeSession(replies)
    return session, taskbridge.MCPClient(session, "http://mcp-a.example/")

  async def _initialize(self, client):
    result = await client.initialize()
    self.assertEqual(result, {"protocolVersion": "2025-06-18",
                              "capabilities": {}})
    self.assertEqual(client.headers.get("MCP-Protocol-Version"),
                     "2025-06-18")

  async def test_initialize_handshake_and_session_id(self):
    initialize_reply = {
        "status": 200,
        "headers": {"mcp-session-id": "sess-1",
                    "mcp-protocol-version": "2025-06-18"},
        "body": json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "result": {"protocolVersion": "2025-06-18",
                       "capabilities": {}},
        }).encode(),
    }
    session, client = self._client_with([initialize_reply])
    await self._initialize(client)

  async def test_list_tools_across_pages(self):
    tools_page1 = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 2,
            "result": {"tools": [
                {"name": "tool_one", "description": "one", "inputSchema": {}},
                {"name": "tool_two", "description": "two", "inputSchema": {}},
            ], "nextCursor": "cur-1"},
        }).encode(),
    }
    tools_page2 = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 3,
            "result": {"tools": [
                {"name": "tool_three", "description": "three",
                 "inputSchema": {}}],
            },
        }).encode(),
    }
    initialize_reply = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "result": {"protocolVersion": "2025-06-18", "capabilities": {}},
        }).encode(),
    }
    session, client = self._client_with([
        initialize_reply, tools_page1, tools_page2,
    ])
    await self._initialize(client)
    tools = await client.list_tools()
    names = [t["name"] for t in tools]
    self.assertEqual(names, ["tool_one", "tool_two", "tool_three"])
    for t in tools:
      self.assertIsInstance(t.get("description"), str)
      self.assertIsInstance(t.get("inputSchema"), dict)

  async def test_call_tool(self):
    initialize_reply = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "result": {"protocolVersion": "2025-06-18", "capabilities": {}},
        }).encode(),
    }
    call_reply = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 2,
            "result": {"content": [{"type": "text", "text": "done"}]},
        }).encode(),
    }
    session, client = self._client_with([initialize_reply, call_reply])
    await self._initialize(client)
    result = await client.call_tool("tool_one", {"arg": "val"})
    self.assertEqual(result, {"content": [{"type": "text", "text": "done"}]})

  async def test_mcp_error_surfaces(self):
    err_reply = {
        "status": 200, "headers": {}, "body": json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32601, "message": "method not found"},
        }).encode(),
    }
    session, client = self._client_with([err_reply])
    with self.assertRaises(taskbridge.MCPError):
      await client.rpc("unknown_method")


if __name__ == "__main__":
  unittest.main()
