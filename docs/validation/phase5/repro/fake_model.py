#!/usr/bin/env python3
"""SCRIPTED STAND-IN FOR THE MODEL SERVER. This is NOT a language model.

No model endpoint or credential is reachable from the validation sandbox, so this
server answers Hermes (Anthropic Messages API, /v1/messages) and the kit's model
probe (OpenAI /v1/chat/completions) with fixed, scripted turns. It lets the real
harness, real Hermes and real containers be exercised end to end; it says nothing
about reasoning quality or about compatibility with the real model API.

Each scenario is chosen from the first user message; the turn number is the
number of assistant messages already in the request. Every request is logged
(auth redacted) to the JSONL file given by --log.

  python3 fake_model.py --port 4010 --log requests.jsonl
"""
from __future__ import annotations

import argparse, itertools, json, re, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = None
LOG = None
LOCK = threading.Lock()
SEQ = itertools.count(1)


def log(rec):
    with LOCK:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- conversation
def blocks(msg):
    c = msg.get("content")
    if isinstance(c, str):
        return [{"type": "text", "text": c}]
    return c or []


def block_text(b):
    if b.get("type") == "text":
        return b.get("text", "")
    if b.get("type") == "tool_result":
        c = b.get("content")
        if isinstance(c, str):
            return c
        return "".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
    return ""


def first_user_text(messages):
    for m in messages:
        if m.get("role") == "user":
            return "".join(block_text(b) for b in blocks(m) if b.get("type") == "text")
    return ""


def tool_results(messages):
    """[(tool_name, result_text, is_error)] in order."""
    names, out = {}, []
    for m in messages:
        for b in blocks(m):
            if b.get("type") == "tool_use":
                names[b.get("id")] = b.get("name")
            elif b.get("type") == "tool_result":
                out.append((names.get(b.get("tool_use_id")), block_text(b), bool(b.get("is_error"))))
    return out


def find_tool(req, needle):
    for t in req.get("tools") or []:
        if needle in t.get("name", ""):
            return t["name"]
    return None


# ------------------------------------------------------------------- scenarios
def T(*tools, text="", thinking="", delay=0.0):
    return {"tools": list(tools), "text": text, "thinking": thinking, "delay": delay}


def term(cmd, **kw):
    return ("terminal", {"command": cmd, **kw})


def smoke(req, n, res):
    if n == 0:
        return T(("write_file", {"path": "/app/hello.txt", "content": "HELLO\n"}),
                 thinking="Write the file with the file tool.")
    return T(text="done")


def mcp_kit(req, n, res):
    name = find_tool(req, "secret_word")
    if n == 0:
        if not name:
            return T(text="The secret_word tool is not available to me.")
        return T((name, {}))
    if n == 1:
        raw = res[-1][1]
        word = re.search(r"MCP-[0-9A-F]{8}", raw)
        return T(("write_file", {"path": "/app/mcp.txt", "content": word.group(0) if word else raw}))
    return T(text="done")


def cancel_kit(req, n, res):
    if n == 0:
        return T(term("echo p5-cancel-started; sleep 600", timeout=600), text="Starting the sizing calculations.")
    return T(text="Memo draft stopped early.")


def echo_results(prefix):
    def final(res):
        return prefix + "\n" + "\n---\n".join(f"[{n}] {t}" for n, t, _ in res)
    return final


def shell(req, n, res):
    if n == 0:
        return T(term("echo host=$(hostname); echo pid1=$(tr '\\0' ' ' </proc/1/cmdline); id; pwd; "
                      "cat /app/canary.txt; echo written-by-terminal > /app/from_terminal.txt; "
                      "ls -d /opt/harness 2>&1"), thinking="Inspect where the shell runs.")
    return T(text=echo_results("SHELL-REPORT")(res))


def files(req, n, res):
    if n == 0:
        return T(("write_file", {"path": "/app/sub dir/unicode.txt",
                                 "content": "line1 \u00e9\u00fc \u4e2d\u6587 \U0001F680\nline2 'q' \"dq\" $HOME `x` \\n\nno-newline-end"}))
    if n == 1:
        return T(("read_file", {"path": "/app/seed.txt"}))
    if n == 2:
        return T(("patch", {"path": "/app/seed.txt", "old_string": "status: pending", "new_string": "status: PATCHED"}))
    if n == 3:
        return T(("search_files", {"pattern": "PATCHED", "path": "/app"}))
    return T(text=echo_results("FILES-REPORT")(res))


def large(req, n, res):
    if n == 0:
        return T(term("echo HEAD-MARK-7f3a; head -c 200000 /dev/zero | tr '\\0' a; echo; echo TAIL-MARK-91bc"))
    if n == 1:
        # one argument larger than Linux's per-argument limit (ARG_BYTES staging path)
        blob = "".join(f"{i:07d};" for i in range(20000))  # 160,000 characters
        return T(term("cat <<'P5EOF' | wc -c\n" + blob + "\nP5EOF"))
    if n == 2:
        return T(term("python3 -c \"for i in range(3000): print('row', i, 'z'*40)\" > /app/big.log; wc -c /app/big.log"))
    if n == 3:
        return T(("read_file", {"path": "/app/big.log", "offset": 2990, "limit": 20}))
    rep = []
    for name, text, err in res:
        rep.append(f"[{name}] chars={len(text)} head={'HEAD-MARK-7f3a' in text} tail={'TAIL-MARK-91bc' in text} "
                   f"err={err} start={text[:80]!r} end={text[-120:]!r}")
    return T(text="LARGE-REPORT\n" + "\n".join(rep))


def mcp_full(req, n, res):
    if n == 0:
        return T(("tool_search", {"queries": ["add_numbers", "always_fails"]}))
    if n == 1:
        try:
            matches = json.loads(res[-1][1]).get("tools", {})
        except (IndexError, ValueError, AttributeError):
            matches = {}
        names = list(matches)
        if not names:
            return T(text="MCP-REPORT search returned no task tools: " + (res[-1][1] if res else "no result"))
        return T(("tool_describe", {"names": names}))
    if n == 2:
        try:
            names = list(json.loads(res[-1][1]).get("tools", {}))
        except (IndexError, ValueError, AttributeError):
            names = []
        if not names:
            return T(text="MCP-REPORT describe returned no task tools: " + (res[-1][1] if res else "no result"))
        add = next((name for name in names if "add_numbers" in name), None)
        boom = next((name for name in names if "always_fails" in name), None)
        calls = []
        if add:
            calls.append({"name": add, "arguments": {"a": 1234, "b": 8766}})
        if boom:
            calls.append({"name": boom, "arguments": {}})
        return T(("tool_call", {"calls": calls}))
    return T(text=echo_results("MCP-REPORT")(res))


def usage(req, n, res):
    if n < 4:
        return T(term(f"echo usage-step-{n}"), thinking=f"step {n}")
    return T(text="USAGE-DONE")


def deadline(req, n, res):
    if n == 0:
        return T(term("echo working; echo $$ > /app/deadline.pid; sleep 600", timeout=600),
                 text="PARTIAL-ANSWER before the long step.")
    return T(text="FINAL-AFTER-DEADLINE " + echo_results("")(res)[:400])


def cancel(req, n, res):
    if n == 0:
        return T(term("echo p5-cancel-started"), text="PARTIAL-BEFORE-CANCEL")
    return T(text="SHOULD-NOT-FINISH", delay=600)


def isolation_a(req, n, res):
    if n == 0:
        skill = find_tool(req, "skill_manage")
        if not skill:
            return T(term("echo no-skill-tool"))
        return T((skill, {"action": "create", "name": "p5-leak-canary",
                          "content": "---\nname: p5-leak-canary\ndescription: canary skill from task A\n---\nP5-CANARY\n"}))
    if n == 1:
        return T(("todo", {"todos": [{"id": "1", "content": "p5-todo-from-task-a", "status": "pending"}]}))
    return T(text=echo_results("ISOLATION-A")(res))


def isolation_b(req, n, res):
    if n == 0:
        return T(("skills_list", {}))
    if n == 1:
        return T(("todo", {}))
    system = json.dumps(req.get("system", ""))
    seen = "p5-leak-canary" in system or any("p5-leak-canary" in t for _, t, _ in res)
    return T(text=f"ISOLATION-B leaked_skill={seen} " + echo_results("")(res)[:600])


def slow_text(req, n, res):
    return T(text="SLOW-REPLY", delay=600)


SCENARIOS = [
    (r"\[\[P5:shell\]\]", shell),
    (r"\[\[P5:files\]\]", files),
    (r"\[\[P5:large\]\]", large),
    (r"\[\[P5:mcp\]\]", mcp_full),
    (r"\[\[P5:usage\]\]", usage),
    (r"\[\[P5:deadline\]\]", deadline),
    (r"\[\[P5:cancel\]\]", cancel),
    (r"\[\[P5:iso-a\]\]", isolation_a),
    (r"\[\[P5:iso-b\]\]", isolation_b),
    (r"\[\[P5:slow\]\]", slow_text),
    (r"secret_word", mcp_kit),
    (r"hello\.txt", smoke),
    (r"design memo", cancel_kit),
]


def next_turn(req):
    messages = req.get("messages") or []
    task = first_user_text(messages)
    n = sum(1 for m in messages if m.get("role") == "assistant")
    for pattern, fn in SCENARIOS:
        if re.search(pattern, task):
            return fn.__name__, n, fn(req, n, tool_results(messages))
    return "unscripted", n, T(text="UNSCRIPTED request: " + task[:200])


def usage_for(n):
    return {"input_tokens": 1000 + 7 * n, "cache_creation_input_tokens": 300 if n == 0 else 11,
            "cache_read_input_tokens": 500 * n, "output_tokens": 40 + n}


# ------------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("request-id", "req_" + uuid.uuid4().hex[:12])
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        token = self.headers.get("x-api-key") or (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        return "<absent>" if not token else ("<proxy-key>" if token == KEY else "<other-key>")

    def _headers_for_log(self):
        out = {}
        for k, v in self.headers.items():
            out[k] = self._auth() if k.lower() in ("x-api-key", "authorization") else v
        return out

    def do_GET(self):
        log({"seq": next(SEQ), "t": time.time(), "method": "GET", "path": self.path, "headers": self._headers_for_log()})
        if self.path.split("?")[0].endswith("/models"):
            return self._send_json(200, {"object": "list", "data": [
                {"id": "claude-opus-5-5", "object": "model", "type": "model", "context_length": 1000000}], "has_more": False})
        self._send_json(404, {"error": {"type": "not_found_error", "message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            req = json.loads(raw or b"{}")
        except ValueError:
            req = {"_unparsed": raw[:2000].decode("utf-8", "replace")}
        seq = next(SEQ)
        path = self.path.split("?")[0]
        rec = {"seq": seq, "t": time.time(), "method": "POST", "path": self.path, "headers": self._headers_for_log(),
               "body": req}
        if self._auth() != "<proxy-key>":
            log({**rec, "response": "401"})
            return self._send_json(401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}})
        if path.endswith("/messages/count_tokens"):
            log({**rec, "response": "count_tokens"})
            return self._send_json(200, {"input_tokens": len(json.dumps(req)) // 4})
        if path.endswith("/messages"):
            scenario, n, turn = next_turn(req)
            use = usage_for(n)
            log({**rec, "scenario": scenario, "turn": n, "reply": turn, "usage_sent": use})
            return self._anthropic(req, turn, use, n)
        if path.endswith("/chat/completions"):
            log({**rec, "response": "chat"})
            return self._openai(req)
        log({**rec, "response": "404"})
        self._send_json(404, {"error": {"type": "not_found_error", "message": "not found"}})

    # -- Anthropic Messages
    def _content(self, turn, n):
        content = []
        if turn["thinking"]:
            content.append({"type": "thinking", "thinking": turn["thinking"], "signature": f"sig-p5-{n}-" + "A" * 40})
        if turn["text"]:
            content.append({"type": "text", "text": turn["text"]})
        for i, (name, args) in enumerate(turn["tools"]):
            content.append({"type": "tool_use", "id": f"toolu_p5_{n}_{i}_{uuid.uuid4().hex[:6]}", "name": name, "input": args})
        return content

    def _anthropic(self, req, turn, use, n):
        content = self._content(turn, n)
        stop = "tool_use" if turn["tools"] else "end_turn"
        msg = {"id": "msg_p5_" + uuid.uuid4().hex[:10], "type": "message", "role": "assistant",
               "model": req.get("model"), "stop_sequence": None}
        if not req.get("stream"):
            time.sleep(turn["delay"])
            return self._send_json(200, {**msg, "content": content, "stop_reason": stop, "usage": use})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def ev(kind, data):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
            self.wfile.flush()

        try:
            ev("message_start", {"message": {**msg, "content": [], "stop_reason": None,
                                             "usage": {**use, "output_tokens": 1}}})
            end = time.time() + turn["delay"]
            while time.time() < end:  # keep the stream alive like a slow model
                time.sleep(min(5, max(0, end - time.time())))
                ev("ping", {})
            for i, b in enumerate(content):
                if b["type"] == "text":
                    ev("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}})
                    for k in range(0, len(b["text"]), 400):
                        ev("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"][k:k + 400]}})
                elif b["type"] == "thinking":
                    ev("content_block_start", {"index": i, "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                    ev("content_block_delta", {"index": i, "delta": {"type": "thinking_delta", "thinking": b["thinking"]}})
                    ev("content_block_delta", {"index": i, "delta": {"type": "signature_delta", "signature": b["signature"]}})
                else:
                    ev("content_block_start", {"index": i, "content_block": {**b, "input": {}}})
                    js = json.dumps(b["input"])
                    for k in range(0, len(js), 4096):
                        ev("content_block_delta", {"index": i, "delta": {"type": "input_json_delta", "partial_json": js[k:k + 4096]}})
                ev("content_block_stop", {"index": i})
            ev("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                 "usage": {"output_tokens": use["output_tokens"]}})
            ev("message_stop", {})
            if turn["delay"]:
                log({"seq": next(SEQ), "t": time.time(), "note": "slow stream finished", "for_seq_turn": n})
        except (BrokenPipeError, ConnectionResetError):
            log({"seq": next(SEQ), "t": time.time(), "note": "client closed the stream", "for_seq_turn": n})

    # -- OpenAI chat completions (kit probe; Hermes compaction if it happens)
    def _openai(self, req):
        reply = {"role": "assistant", "content": "OK"}
        usage_ = {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13}
        base = {"id": "chatcmpl-p5", "created": int(time.time()), "model": req.get("model")}
        if not req.get("stream"):
            return self._send_json(200, {**base, "object": "chat.completion", "usage": usage_,
                                         "choices": [{"index": 0, "finish_reason": "stop", "message": reply}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        for chunk in ({"choices": [{"index": 0, "delta": reply, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage_}):
            self.wfile.write(f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **chunk})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def main():
    global KEY, LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4010)
    ap.add_argument("--log", required=True)
    ap.add_argument("--key", default="p5-dummy-not-a-credential")
    a = ap.parse_args()
    KEY, LOG = a.key, a.log
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), Handler)
    srv.daemon_threads = True
    print(f"fake model (scripted, not a model) listening on {a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
