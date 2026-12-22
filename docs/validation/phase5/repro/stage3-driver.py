#!/usr/bin/env python3
"""Stage 3 live smoke tests of the harness, using the PLE kit's own protocol client.

Real: the kit (Stack, egress proxy, Relay, DockerExecutor, task-container limits),
Docker, the serve image built from the submission's install command (pinned
Hermes), and the harness code. NOT real: the model (stub/fake_model.py) and the
base images (locally assembled substitutes for debian:bookworm/python:3.12-slim).

  cd ~/ple-benchmark && uv run python ~/p5/stage3/driver.py --image <serve image> \
      --model-log ~/p5/results/stage3/model.jsonl --out ~/p5/results/stage3 [--only t2,t3]
"""
from __future__ import annotations

import argparse, asyncio, dataclasses, functools, hashlib, json, pathlib, subprocess, sys, time, traceback, uuid

PLE = pathlib.Path.home() / "ple-benchmark"
sys.path.insert(0, str(PLE))
from kit import check, protocol, relay, spec, stack  # noqa: E402

KEY = "p5-dummy-not-a-credential"
PROXY_URL = "http://127.0.0.1:4010"
ENTRY = pathlib.Path.home() / "hermes-ple-engine"
RAW_WRAPPER = (
    "import sys, taskbridge, serve\n"
    "_orig = serve.Events.on_line\n"
    "async def tee(self, line):\n"
    "  sys.stderr.write('P5RAW ' + line.decode('utf-8', 'replace').rstrip() + '\\n'); sys.stderr.flush()\n"
    "  await _orig(self, line)\n"
    "serve.Events.on_line = tee\n"
    "taskbridge.run(serve.solve)\n"
)
# DIAGNOSTIC ONLY (not the submission): D1 moves --run-budget into config.yaml, as Hermes's error
# message suggests, so that the behaviour hidden behind that blocker can be observed.
D1_PATCH = (
    "import json, pathlib, taskbridge\n"
    "_rp = taskbridge.run_process\n"
    "async def rp(argv, session, **kw):\n"
    "  if '--run-budget' in argv:\n"
    "    i = argv.index('--run-budget'); budget = int(argv[i + 1]); argv = argv[:i] + argv[i + 2:]\n"
    "    cfg = pathlib.Path(kw['env']['HERMES_HOME']) / 'config.yaml'\n"
    "    data = json.loads(cfg.read_text()); data['agent']['run_budget_seconds'] = budget; cfg.write_text(json.dumps(data))\n"
    "  return await _rp(argv, session, **kw)\n"
    "taskbridge.run_process = rp\n"
)
VARIANTS = {"asis": "", "d1": D1_PATCH}


def sh(*args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def dexec(container, script, user=None):
    cmd = ["docker", "exec"] + (["-u", user] if user else []) + [container, "bash", "-c", script]
    return sh(*cmd, timeout=60)


def procs(container):
    r = sh("docker", "top", container, "-eo", "pid,ppid,etimes,cmd")
    return r.stdout.strip().splitlines()[1:]


class Suite:
    def __init__(self, a):
        self.a = a
        self.out = pathlib.Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.results = []
        self.ran = []  # per task run in the current test: did Hermes call the model at all?
        self.sub = spec.load(ENTRY)
        self.rt = check.runtime(self.sub, {"MODEL_PROXY_URL": PROXY_URL, "MODEL_PROXY_KEY": KEY})

    # ------------------------------------------------------------------ infra
    def start_stack(self, raw=True):
        st = stack.Stack()
        command = spec.fill(self.sub.serve, protocol.PORT)
        if raw:  # identical harness; only tees Hermes' stream-json lines to stderr (plus a variant's patch)
            command = (f"cd /opt/harness/src && PYTHONPATH=/opt/harness/src exec /opt/harness/venv/bin/python -c "
                       f"{sh_quote(VARIANTS[self.a.variant] + RAW_WRAPPER)}")
        env_file = self.out / f".env-{st.id}"
        stack.write_env_file(env_file, self.rt.env)
        try:
            st.start(image=self.a.image, command=command, env_file=str(env_file), allow=self.rt.allow,
                     exceptions=self.rt.exceptions)
        finally:
            env_file.unlink(missing_ok=True)
        return st

    def task_container(self, stub: str | None = None):
        name = f"plebench-task-p5-{uuid.uuid4().hex[:10]}"
        command = ("python3", "-I", "-c", stub, str(check.MCP_PORT)) if stub else ("sleep", "infinity")
        stack.docker("run", "-d", "--name", name, "--network", "none", *check.TASK_LIMITS, *stack.LOG_OPTS,
                     "-w", "/app", check.TASK_IMAGE, *command, timeout=120)
        if stub:
            for _ in range(30):
                if sh("docker", "logs", name).stdout.strip():
                    break
                time.sleep(1)
        return name

    async def run_task(self, st, task, instruction, *, timeout=600.0, mcp=None, cancel_after=None):
        rl = relay.Relay(relay.DockerExecutor(task), workdir="/app", stack=st, mcp_servers=mcp,
                         agent_timeout_sec=timeout)
        ws = await rl.connect(st.url, alive=lambda: asyncio.to_thread(st.running), start=time.monotonic())
        t0 = time.time()
        o = await rl.run(ws, instruction, cancel_after=cancel_after)
        t1 = time.time()
        self.ran.append(any(r.get("method") == "POST" and r.get("scenario") for r in self.model_requests(t0)))
        return rl, o, t0, t1

    def model_requests(self, t0, t1=None):
        reqs = []
        path = pathlib.Path(self.a.model_log)
        for line in path.read_text().splitlines() if path.exists() else []:
            r = json.loads(line)
            if r["t"] >= t0 and (t1 is None or r["t"] <= t1):
                reqs.append(r)
        return reqs

    def record(self, test, title, expected, observed, checks: dict, notes=""):
        result = "PASS" if checks and all(checks.values()) else "FAIL"
        if self.ran and not all(self.ran):
            # Hermes never reached the model: the behaviour under test was not exercised
            result = "BLOCKED"
            checks = {"hermes_reached_model": False, **checks}
        self.results.append({"id": test, "title": title, "expected": expected, "observed": observed,
                             "checks": checks, "result": result, "notes": notes})
        print(f"[{result}] {test} {title}: " + ", ".join(f"{k}={'ok' if v else 'NO'}" for k, v in checks.items()), flush=True)

    def save(self, name, st, outcome, extra=None):
        d = self.out / name
        d.mkdir(exist_ok=True)
        (d / "outcome.json").write_text(json.dumps(check.outcome_record(outcome), indent=1, default=str))
        (d / "relay.log").write_text("\n".join(outcome.log) + "\n")
        (d / "serve.log").write_bytes(st.logs("serve"))
        (d / "egress.log").write_bytes(st.logs("egress"))
        if extra:
            (d / "extra.json").write_text(json.dumps(extra, indent=1, default=str))

    def raw_events(self, st):
        events = []
        for line in st.logs("serve").decode("utf-8", "replace").splitlines():
            if line.startswith("P5RAW "):
                try:
                    events.append(json.loads(line[6:]))
                except ValueError:
                    events.append({"type": "<unparsable>", "raw": line[6:200]})
        return events


def sh_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


async def wait_idle(st, seconds=10):
    """Returns (serve process list, /tmp listing) after the harness had time to clean up."""
    await asyncio.sleep(seconds)
    return procs(st.serve), dexec(st.serve, "ls -A /tmp").stdout.split()


# ----------------------------------------------------------------------- tests
async def t1_install(s: Suite):
    name = f"p5-inspect-{uuid.uuid4().hex[:8]}"
    r = sh("docker", "run", "--rm", "--name", name, "--network", "none", s.a.image, "bash", "-c",
           "/opt/harness/venv/bin/hermes --version 2>&1; echo ---; /opt/harness/venv/bin/python --version; "
           "echo ---; test ! -e /opt/harness/hermes/.git && echo no-git-dir; "
           "cd /opt/harness/hermes && find . -type f -name '*.py' -not -path '*/__pycache__/*' -exec sha256sum {} + | sort -k2",
           timeout=120)
    (s.out / "t1-image.txt").write_text(r.stdout + r.stderr)
    version, _, rest = r.stdout.partition("---\n")
    pyver, _, rest = rest.partition("---\n")
    lines = [l for l in rest.splitlines() if l[:1] != "n"]
    image_files = {l.split("  ", 1)[1]: l.split("  ", 1)[0] for l in lines if "  " in l}
    pin = pathlib.Path("/tmp/hermes-pin")
    head = sh("git", "-C", str(pin), "rev-parse", "HEAD").stdout.strip()
    differ, only_image = [], []
    for rel, digest in image_files.items():
        f = pin / rel
        if not f.exists():
            only_image.append(rel)
        elif hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            differ.append(rel)
    observed = {"hermes_version": version.strip(), "python": pyver.strip(), "py_files_in_image": len(image_files),
                "differs_from_pin": differ, "only_in_image": only_image[:10], "pin_clone_head": head}
    s.record("t1", "Hermes starts from the pinned install",
             "hermes --version runs; /opt/harness/hermes equals commit a6a7059 except the thinking_patch.py target",
             observed,
             {"hermes_runs": r.returncode == 0 and "Hermes" in version,
              "pin_clone_is_pinned_sha": head == "a6a705983d77be85fa50121eb5f7768f4f6c321d",
              "only_thinking_policy_differs": differ == ["./agent/anthropic_thinking_policy.py"],
              "no_unexpected_files": not only_image})


async def t2_shell(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        canary = "CANARY-" + uuid.uuid4().hex
        dexec(task, f"echo {canary} > /app/canary.txt")
        task_host = dexec(task, "hostname").stdout.strip()
        serve_host = dexec(st.serve, "hostname").stdout.strip()
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:shell]] Inspect the environment.")
        wrote = dexec(task, "cat /app/from_terminal.txt").stdout.strip()
        in_serve = dexec(st.serve, "ls /app 2>&1").stdout.strip()
        s.save("t2", st, o, {"raw_events": s.raw_events(st)})
        f = o.final_message
        s.record("t2", "Shell commands run in the task container, not on the harness host",
                 "tool output shows the task container's hostname and its private canary; the file lands in the task container",
                 {"final_message": f, "task_hostname": task_host, "serve_hostname": serve_host,
                  "from_terminal.txt": wrote, "serve_/app": in_serve, "status": o.status, "reason": o.reason},
                 {"completed": o.status == "completed", "canary_seen": canary in f,
                  "task_hostname_seen": f"host={task_host}" in f, "not_serve_host": f"host={serve_host}" not in f,
                  "file_in_task": wrote == "written-by-terminal", "no_/opt/harness_in_shell": "No such file" in f})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t3_files(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        token = "SEED-" + uuid.uuid4().hex
        dexec(task, f"printf 'token: {token}\\nstatus: pending\\nlast line \\xc3\\xa9\\n' > /app/seed.txt")
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:files]] Exercise the file tools.")
        expected = "line1 \u00e9\u00fc \u4e2d\u6587 \U0001F680\nline2 'q' \"dq\" $HOME `x` \\n\nno-newline-end"
        got = sh("docker", "exec", task, "cat", "/app/sub dir/unicode.txt").stdout
        seed = sh("docker", "exec", task, "cat", "/app/seed.txt").stdout
        results = [e for e in s.raw_events(st) if e.get("type") == "tool_result"]
        s.save("t3", st, o, {"raw_events": s.raw_events(st)})
        f = o.final_message
        s.record("t3", "File reads and writes reach the container",
                 "write_file is byte-exact in the task container; read_file returns seeded content; patch and search_files act on it",
                 {"status": o.status, "written": got, "seed_after": seed, "final_message": f[:3000],
                  "tool_results": len(results)},
                 {"completed": o.status == "completed", "write_byte_exact": got == expected,
                  "read_has_token": token in f, "patch_applied": "status: PATCHED" in seed and "pending" not in seed,
                  "search_found": "[search_files]" in f and "PATCHED" in f.split("[search_files]", 1)[-1]})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t4_large(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:large]] Produce and read large outputs.")
        reqs = [r for r in s.model_requests(t0) if r.get("scenario") == "large"]
        sent = reqs[-1]["body"]["messages"] if reqs else []
        results = []
        for m in sent:
            for b in m.get("content") if isinstance(m.get("content"), list) else []:
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    results.append(c if isinstance(c, str) else "".join(x.get("text", "") for x in c))
        big_size = dexec(task, "wc -c < /app/big.log").stdout.strip()
        s.save("t4", st, o, {"raw_events": s.raw_events(st), "tool_result_lengths": [len(r) for r in results]})
        r1, r2, r3, r4 = (results + [""] * 4)[:4]
        serve_tmp = dexec(st.serve, "find /tmp -name '*terminal-output*' | head").stdout.strip()
        s.record("t4", "Large command output is retrieved correctly",
                 "200 kB output reaches the model with head and tail (truncation allowed, marked); 160 kB command runs "
                 "(wc -c = 160001); large file page read works; no host-side spill path is offered to the model",
                 {"status": o.status, "result_lengths": [len(r) for r in results], "r1_start": r1[:200],
                  "r1_end": r1[-300:], "r2": r2[:300], "r4_start": r4[:300], "big.log_bytes": big_size,
                  "serve_spill_files": serve_tmp, "final_message": o.final_message[:2000]},
                 {"completed": o.status == "completed", "four_results": len(results) == 4,
                  "head_and_tail": "HEAD-MARK-7f3a" in r1 and "TAIL-MARK-91bc" in r1,
                  "oversized_command_ok": "160001" in r2,
                  "file_page_ok": "row 2995" in r4,
                  "no_host_paths": not any("/tmp/hermes-" in r for r in results)})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


MCP2 = check.MCP_STUB.replace(
    'TOOL = {"name": "secret_word", "description": "Returns the secret word.",\n        "inputSchema": {"type": "object", "properties": {}}}',
    'TOOL = {"name": "add_numbers", "description": "Adds a and b.",\n        "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]}}\n'
    'BOOM = {"name": "always_fails", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}}',
).replace('"tools/list": {"tools": [TOOL]}', '"tools/list": {"tools": [TOOL, BOOM]}').replace(
    'if params.get("name") == TOOL["name"]:\n        results["tools/call"] = {"content": [{"type": "text", "text": WORD}], "isError": False}',
    'if params.get("name") == "add_numbers":\n        args = params.get("arguments") or {}\n'
    '        results["tools/call"] = {"content": [{"type": "text", "text": "SUM=%d" % (args["a"] + args["b"])}], "isError": False}\n'
    '    if params.get("name") == "always_fails":\n'
    '        results["tools/call"] = {"content": [{"type": "text", "text": "BOOM-ERROR-41"}], "isError": True}')


async def t5_mcp(s: Suite):
    assert "add_numbers" in MCP2 and "always_fails" in MCP2
    st = s.start_stack()
    task = s.task_container(stub=MCP2)
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:mcp]] Use the task's MCP tools.", mcp=check.MCP_SERVERS)
        reqs = [r for r in s.model_requests(t0) if r.get("scenario") == "mcp_full"]
        events = s.raw_events(st)
        bridge_tools = [e.get("name") for e in events if e.get("type") == "tool_use"]
        calls = []
        for req in reqs:
            for msg in req.get("body", {}).get("messages", []):
                content = msg.get("content") or []
                if isinstance(content, dict):
                    content = [content]
                for block in content if isinstance(content, list) else []:
                    if block.get("type") == "tool_use" and block.get("name") == "tool_call":
                        calls.extend(c.get("name", "") for c in block.get("input", {}).get("calls", []))
        mcp_results = [e.get("output", "") for e in events if e.get("type") == "tool_result"]
        mcp_results_text = "\\n".join(str(x) for x in mcp_results)
        s.save("t5", st, o, {"raw_events": events, "bridge_tools_used": bridge_tools,
                             "mcp_tools_called": calls, "mcp_tool_results": mcp_results})
        f = o.final_message
        s.record("t5", "Task MCP servers are discovered and their tools can be invoked",
                 "tool_search finds both task tools; tool_call invokes add_numbers(1234, 8766) and always_fails; results and error are returned",
                 {"status": o.status, "bridge_tools_used": bridge_tools, "mcp_tools_called": calls,
                  "request_kinds": o.kinds, "final_message": f[:3000], "mcp_tool_results": mcp_results_text[:3000]},
                 {"completed": o.status == "completed", "discovered": "tool_search" in bridge_tools and
                  "tool_describe" in bridge_tools and len(calls) == 2,
                  "called_with_args": "SUM=10000" in mcp_results_text,
                  "error_surfaced": "BOOM-ERROR-41" in mcp_results_text,
                  "went_through_relay": o.kinds.get("http", 0) > 0})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t6_t7_stream_usage(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:usage]] Run a few steps.")
        reqs = [r for r in s.model_requests(t0) if r.get("scenario") == "usage"]
        sent = {k: sum(r["usage_sent"][k] for r in reqs) for k in
                ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}
        expected_usage = {"input_tokens": sent["input_tokens"] + sent["cache_creation_input_tokens"] + sent["cache_read_input_tokens"],
                          "output_tokens": sent["output_tokens"], "cache_read_tokens": sent["cache_read_input_tokens"]}
        events = s.raw_events(st)
        kinds = [e.get("type") for e in events]
        result = next((e for e in reversed(events) if e.get("type") == "result"), {})
        s.save("t6-t7", st, o, {"raw_events": events})
        s.record("t6", "Stream-JSON events, including the final response, parse correctly",
                 "raw events include text/tool_use/tool_result and a result event with text and tokens; "
                 "harness final message equals the scripted final reply",
                 {"status": o.status, "event_types": sorted(set(map(str, kinds))), "result_event": result,
                  "final_message": o.final_message},
                 {"completed": o.status == "completed", "final_exact": o.final_message == "USAGE-DONE",
                  "has_tool_events": "tool_use" in kinds and "tool_result" in kinds,
                  "result_has_text_and_tokens": isinstance(result.get("tokens"), dict) and result.get("text") == "USAGE-DONE",
                  "no_unparsable_lines": "<unparsable>" not in kinds})
        s.record("t7", "Token usage is reported correctly",
                 f"usage frame equals the scripted totals {expected_usage} over {len(reqs)} model calls",
                 {"reported": o.usage, "expected": expected_usage, "scripted_sums": sent,
                  "hermes_result_tokens": result.get("tokens"), "models": o.models, "model_calls": len(reqs)},
                 {"five_model_calls": len(reqs) == 5, "input_matches": o.usage["input_tokens"] == expected_usage["input_tokens"],
                  "output_matches": o.usage["output_tokens"] == expected_usage["output_tokens"],
                  "cache_read_matches": o.usage["cache_read_tokens"] == expected_usage["cache_read_tokens"]})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8_deadline(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        limit = 150.0
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:deadline]] Long task.", timeout=limit)
        serve_after, tmp_after = await wait_idle(st, 60)
        task_after = procs(task)
        s.save("t8-deadline", st, o, {"raw_events": s.raw_events(st), "serve_procs": serve_after, "task_procs": task_after})
        late = [r for r in s.model_requests(t1) if r.get("method") == "POST"]
        s.record("t8a", "Deadline terminates the process cleanly",
                 f"with a {limit:.0f} s limit the harness stops Hermes ~60 s early, sends done with a final message, "
                 "and no Hermes process or task command survives",
                 {"status": o.status, "reason": o.reason, "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:600],
                  "usage": o.usage, "serve_procs": serve_after, "serve_tmp": tmp_after, "task_procs": task_after,
                  "model_requests_after_done": len(late)},
                 {"done_before_deadline": o.status == "completed" and t1 - t0 < limit,
                  "has_partial_answer": bool(o.final_message.strip()),
                  "no_hermes_left": not any("hermes" in p for p in serve_after),
                  "task_command_killed": not any("sleep 600" in p for p in task_after),
                  "home_removed": not any(x.startswith("hermes-") for x in tmp_after),
                  "no_late_model_calls": not late})
        s.record("t7b", "Token usage is reported for a deadline-stopped run",
                 "usage for the completed model call is reported even though Hermes was stopped",
                 {"usage": o.usage, "models": o.models},
                 {"usage_reported": bool(o.models) and o.usage["output_tokens"] > 0})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8_cancel(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:cancel]] Long task.", cancel_after=30)
        serve_after, tmp_after = await wait_idle(st, 60)
        task_after = procs(task)
        s.save("t8-cancel", st, o, {"raw_events": s.raw_events(st), "serve_procs": serve_after, "task_procs": task_after})
        late = [r for r in s.model_requests(t1) if r.get("method") == "POST"]
        s.record("t8b", "Cancellation terminates the process cleanly",
                 "done within the cancel grace with the partial answer; no Hermes process left; foreground task command killed",
                 {"status": o.status, "reason": o.reason, "done_after_cancel": o.done_after_cancel,
                  "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:400], "usage": o.usage,
                  "serve_procs": serve_after, "serve_tmp": tmp_after, "task_procs": task_after,
                  "model_requests_after_done": len(late)},
                 {"done_in_grace": o.done_after_cancel, "has_partial_answer": "PARTIAL-BEFORE-CANCEL" in o.final_message,
                  "no_hermes_left": not any("hermes" in p for p in serve_after),
                  "foreground_killed": not any("sleep 600" in p for p in task_after),
                  "home_removed": not any(x.startswith("hermes-") for x in tmp_after),
                  "no_late_model_calls": not late},
                 notes="the detached 'sleep 731' in task_procs is reported for information: the task container belongs to the evaluator")
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8c_deadline_mid_reply(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:slow]] Think for a long time.", timeout=150.0)
        serve_after, tmp_after = await wait_idle(st, 60)
        observed_until = time.time()
        notes = [r for r in s.model_requests(t0) if r.get("note")]
        closed = [round(r["t"] - t1, 1) for r in notes if "closed" in r["note"]]
        s.save("t8-deadline-mid-reply", st, o, {"raw_events": s.raw_events(st), "serve_procs": serve_after})
        s.record("t8c", "Deadline during a long model reply terminates the process cleanly",
                 "harness sends done before the deadline and closes the in-flight model stream; no Hermes process remains",
                 {"status": o.status, "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:300],
                  "serve_procs": serve_after, "serve_tmp": tmp_after,
                  "model_stream_closed_s_after_done": closed, "watched_s_after_done": round(observed_until - t1, 1)},
                 {"done_before_deadline": t1 - t0 < 150.0, "model_stream_closed": bool(closed),
                  "no_hermes_left": not any("hermes" in p for p in serve_after),
                  "home_removed": not any(x.startswith("hermes-") for x in tmp_after)})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t9_t10_isolation(s: Suite):
    st = s.start_stack()
    task_a, task_b = s.task_container(), s.task_container()
    try:
        baseline = procs(st.serve)
        rl, oa, a0, a1 = await s.run_task(st, task_a, "[[P5:iso-a]] Create state.")
        mid_procs, mid_tmp = await wait_idle(st, 3)
        events_a = s.raw_events(st)
        rl, ob, b0, b1 = await s.run_task(st, task_b, "[[P5:iso-b]] Look for state.")
        end_procs, end_tmp = await wait_idle(st, 8)
        s.save("t9-t10", st, ob, {"outcome_a": check.outcome_record(oa), "raw_events": s.raw_events(st),
                                  "baseline": baseline, "mid": mid_procs, "end": end_procs, "tmp": [mid_tmp, end_tmp]})
        s.record("t9", "Separate tasks get isolated Hermes homes",
                 "a skill and todo created by task A are invisible to task B in the same serve process; A's home is removed",
                 {"a_final": oa.final_message[:800], "b_final": ob.final_message[:800], "tmp_between": mid_tmp,
                  "tmp_after": end_tmp},
                 {"a_created_state": "p5-leak-canary" in oa.final_message or "p5-leak-canary" in json.dumps(events_a),
                  "both_completed": oa.status == ob.status == "completed",
                  "skill_not_leaked": "leaked_skill=False" in ob.final_message,
                  "todo_not_leaked": "p5-todo-from-task-a" not in ob.final_message,
                  "homes_removed": not any(x.startswith("hermes-") for x in mid_tmp + end_tmp)})
        after = [r for r in s.model_requests(b1 + 1) if r.get("method") == "POST"]
        egress = st.logs("egress").decode("utf-8", "replace").splitlines()
        s.record("t10", "No subprocesses or relay requests remain after task termination",
                 "serve container returns to its baseline processes; no model or relay traffic after done",
                 {"baseline_procs": baseline, "procs_after_a": mid_procs, "procs_after_b": end_procs,
                  "model_requests_after_done": len(after), "egress_tail": egress[-4:]},
                 {"same_process_count_after_a": len(mid_procs) == len(baseline),
                  "same_process_count_after_b": len(end_procs) == len(baseline),
                  "no_late_model_calls": not after},
                 notes="t8a/t8b also check for survivors after deadline and cancellation")
    finally:
        sh("docker", "rm", "-f", task_a, task_b)
        st.stop()


TESTS = {"t1": t1_install, "t2": t2_shell, "t3": t3_files, "t4": t4_large, "t5": t5_mcp,
         "t6": t6_t7_stream_usage, "t8a": t8_deadline, "t8b": t8_cancel, "t8c": t8c_deadline_mid_reply,
         "t9": t9_t10_isolation}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--model-log", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--variant", default="asis", choices=sorted(VARIANTS))
    a = ap.parse_args()
    s = Suite(a)
    for key, fn in TESTS.items():
        if a.only and key not in a.only.split(","):
            continue
        try:
            s.ran = []
            await fn(s)
        except Exception as exc:  # a test that crashed is reported, never passed
            traceback.print_exc()
            s.results.append({"id": key, "title": fn.__name__, "result": "ERROR", "observed": repr(exc), "checks": {}})
        (s.out / f"results{'-' + a.only.replace(',', '_') if a.only else ''}.json").write_text(
            json.dumps(s.results, indent=1, default=str))
    print(json.dumps({r["id"]: r["result"] for r in s.results}))


if __name__ == "__main__":
    asyncio.run(main())
