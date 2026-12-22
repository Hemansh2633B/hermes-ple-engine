#!/usr/bin/env python3
"""End-to-end Phase 6.5 acceptance suite using the pinned PLE kit and real Docker.

The production submission entry is launched unchanged in the PLE serve container.
Docker, task container, egress proxy, relay, and pinned Hermes installation are
real. Only the deterministic model endpoint is scripted; this is protocol/runtime
acceptance evidence, not a model-quality benchmark.

  cd ~/ple-benchmark && uv run python ~/p5/stage3/driver.py --image <serve image> \
      --model-log ~/p5/results/stage3/model.jsonl --out ~/p5/results/stage3 [--only t2,t3]
"""
from __future__ import annotations

import argparse, asyncio, dataclasses, functools, hashlib, json, os, pathlib, re, subprocess, sys, time, traceback, uuid

PLE = pathlib.Path(os.environ.get("PLE_BENCHMARK", pathlib.Path(__file__).resolve().parents[1] / "ple-benchmark"))
ENTRY = pathlib.Path(os.environ.get("PLE_SUBMISSION", pathlib.Path(__file__).resolve().parents[1])).resolve()
HERMES_PIN = pathlib.Path(os.environ.get("HERMES_PIN", pathlib.Path.home() / "hermes-pin")).resolve()
sys.path.insert(0, str(PLE))
from kit import check, protocol, relay, spec, stack  # noqa: E402

KEY = "phase65-scripted-runtime-key"
PROXY_URL = os.environ.get("MODEL_PROXY_URL", "http://127.0.0.1:4010")


def sh(*args, **kw):
    return subprocess.run(args, capture_output=True, text=True, **kw)


def dexec(container, script, user=None):
    cmd = ["docker", "exec"] + (["-u", user] if user else []) + [container, "bash", "-c", script]
    return sh(*cmd, timeout=60)


def procs(container):
    # Include stable numeric identity and process-group/session IDs in every
    # lifecycle snapshot. Fall back only if procps is absent in the image.
    r = dexec(container, "ps -eo pid=,ppid=,pgid=,sid=,stat=,etimes=,args=")
    if r.returncode == 0:
        rows = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        # Exclude the one-off observer shell/ps commands themselves.
        return [row for row in rows if "ps -eo pid=" not in row]
    r = sh("docker", "top", container, "-eo", "pid,ppid,etimes,cmd")
    return r.stdout.strip().splitlines()[1:]


def pid_set(rows):
    """Extract the first PID column from process snapshots for identity checks."""
    pids = set()
    for row in rows:
        try:
            pids.add(int(row.split()[0]))
        except (ValueError, IndexError):
            continue
    return pids


def docker_processes(container):
    """Capture host PID/PGID/SID identities for a live container's processes."""
    r = sh("docker", "top", container, "-eo", "pid,ppid,pgid,sid,stat,etimes,args")
    return r.stdout.strip().splitlines()[1:] if r.returncode == 0 else []


def host_processes():
    r = sh("ps", "-eo", "pid,ppid,pgid,sid,stat,etimes,args")
    return r.stdout.strip().splitlines()[1:]


def process_identity(row):
    """Stable-enough (PID, PGID, command) key across Docker teardown snapshots."""
    fields = row.split(maxsplit=6)
    if len(fields) < 7:
        return None
    return fields[0], fields[2], fields[6]


def host_hermes_processes():
    """List host processes whose executable/argv is Hermes, not this repo path."""
    return [line for line in host_processes()
            if re.search(r"(?<![\w-])hermes(?:\s|$)", line.lower())]


class Suite:
    def __init__(self, a):
        self.a = a
        self.out = pathlib.Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.results = []
        self.ran = []  # per task run in the current test: did Hermes call the model at all?
        self.process_history = []
        self.sub = spec.load(ENTRY)
        self.rt = check.runtime(self.sub, {"MODEL_PROXY_URL": PROXY_URL, "MODEL_PROXY_KEY": KEY})

    # ------------------------------------------------------------------ infra
    def start_stack(self):
        st = stack.Stack()
        # Use the exact production serve command from submission.yaml; no wrappers,
        # monkeypatches, or diagnostic variants are injected into the container.
        command = spec.fill(self.sub.serve, protocol.PORT)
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
        samples = []
        sampling = True

        async def sample_processes():
            while sampling:
                serve_processes, task_processes = await asyncio.gather(
                    asyncio.to_thread(procs, st.serve), asyncio.to_thread(procs, task)
                )
                snap = {"t": time.time(), "serve": serve_processes, "task": task_processes}
                if not samples or snap["serve"] != samples[-1]["serve"] or snap["task"] != samples[-1]["task"]:
                    samples.append(snap)
                await asyncio.sleep(0.4)

        monitor = asyncio.create_task(sample_processes())
        t0 = time.time()
        try:
            o = await rl.run(ws, instruction, cancel_after=cancel_after)
        finally:
            t1 = time.time()
            sampling = False
            await monitor
        samples.append({"t": t1, "serve": procs(st.serve), "task": procs(task)})
        self.process_history.append({"start": t0, "end": t1, "samples": samples})
        self.ran.append(any(r.get("method") == "POST" and r.get("scenario") for r in self.model_requests(t0, t1)))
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

    def api_evidence(self, requests):
        """Summarize recorded Anthropic tool-use/tool-result blocks without wrappers."""
        tool_uses, tool_results = [], []
        for req in requests:
            body = req.get("body", {})
            for message in body.get("messages", []):
                content = message.get("content") or []
                if isinstance(content, dict):
                    content = [content]
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use":
                        tool_uses.append({"name": block.get("name"), "input": block.get("input")})
                    elif block.get("type") == "tool_result":
                        value = block.get("content", "")
                        if isinstance(value, list):
                            value = "".join(x.get("text", "") for x in value if isinstance(x, dict))
                        tool_results.append({"text": str(value), "is_error": block.get("is_error", False)})
        return {"tool_uses": tool_uses, "tool_results": tool_results}


def sh_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


async def wait_idle(st, seconds=10):
    """Returns (serve process list, /tmp listing) after the harness had time to clean up."""
    await asyncio.sleep(seconds)
    return procs(st.serve), dexec(st.serve, "ls -A /tmp").stdout.split()


def cleanup_warning(st):
    logs = st.logs("serve").decode("utf-8", "replace")
    return [line for line in logs.splitlines() if "retaining its home" in line]


def home_cleanup_observation(st, proc_rows, tmp_entries):
    retained = [name for name in tmp_entries if name.startswith("hermes-")]
    warnings = cleanup_warning(st)
    no_hermes_process = not any("hermes" in row.lower() for row in proc_rows)
    safely_retained = bool(retained) and bool(warnings) and no_hermes_process
    return {"retained_homes": retained, "cleanup_warnings": warnings,
            "no_hermes_process": no_hermes_process,
            "removed_or_documented_fail_closed_retention": not retained or safely_retained}


# ----------------------------------------------------------------------- tests
async def t1_install(s: Suite):
    name = f"phase65-inspect-{uuid.uuid4().hex[:8]}"
    r = sh("docker", "run", "--rm", "--name", name, "--network", "none", s.a.image, "bash", "-c",
           "/opt/harness/venv/bin/hermes --version 2>&1; echo ---; /opt/harness/venv/bin/python --version; "
           "echo ---; test ! -e /opt/harness/hermes/.git && echo no-git-dir; "
           "cd /opt/harness/hermes && find . -type f -name '*.py' -not -path '*/__pycache__/*' -exec sha256sum {} + | sort -k2",
           timeout=120)
    (s.out / "t1-image.txt").write_text(r.stdout + r.stderr)
    version, _, rest = r.stdout.partition("---\n")
    pyver, _, rest = rest.partition("---\n")
    lines = [line for line in rest.splitlines() if line[:1] != "n"]
    image_files = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in lines if "  " in line}
    head = sh("git", "-C", str(HERMES_PIN), "rev-parse", "HEAD").stdout.strip()
    differ, only_image = [], []
    for rel, digest in image_files.items():
        source = HERMES_PIN / rel
        if not source.exists():
            only_image.append(rel)
        elif hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            differ.append(rel)

    # Exercise the freshly built production image through the real PLE relay.
    st = s.start_stack()
    task = s.task_container()
    try:
        _, outcome, started, ended = await s.run_task(
            st, task, "[[P5:smoke]] Please create /app/hello.txt containing HELLO."
        )
        hello = dexec(task, "cat /app/hello.txt").stdout.strip()
        requests = [req for req in s.model_requests(started, ended) if req.get("method") == "POST"]
        s.save("t1", st, outcome, {"model_requests": requests, "process_samples": s.process_history[-1]})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()

    observed = {"hermes_version": version.strip(), "python": pyver.strip(), "py_files_in_image": len(image_files),
                "differs_from_pin": differ, "only_in_image": only_image[:10], "pin_clone_head": head,
                "first_request_count": len(requests), "scenario": requests[0].get("scenario") if requests else None,
                "task_file": hello, "final_message": outcome.final_message,
                "elapsed_seconds": round(ended - started, 2)}
    s.record("t1", "Pinned install starts Hermes and reaches the scripted model",
             "exact pin and Python 3.14 install; first POST is from Hermes; tool writes /app/hello.txt; final answer returns",
             observed,
             {"hermes_runs": r.returncode == 0 and "Hermes" in version,
              "python_314": "Python 3.14" in pyver,
              "pin_clone_is_pinned_sha": head == "a6a705983d77be85fa50121eb5f7768f4f6c321d",
              "only_thinking_policy_differs": differ == ["./agent/anthropic_thinking_policy.py"],
              "no_unexpected_files": not only_image,
              "first_request_from_Hermes": bool(requests) and requests[0].get("scenario") == "smoke",
              "request_logged_with_scripted_reply": bool(requests) and bool(requests[0].get("reply")),
              "task_container_write": hello == "HELLO",
              "final_answer": outcome.status == "completed" and outcome.final_message == "done"})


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
        s.save("t2", st, o, {"process_samples": s.process_history[-1]})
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
        requests = s.model_requests(t0, t1)
        api = s.api_evidence(requests)
        s.save("t3", st, o, {"api_evidence": api, "process_samples": s.process_history[-1]})
        f = o.final_message
        s.record("t3", "File reads and writes reach the container",
                 "write_file is byte-exact in the task container; read_file returns seeded content; patch and search_files act on it",
                 {"status": o.status, "written": got, "seed_after": seed, "final_message": f[:3000],
                  "tool_uses": [x.get("name") for x in api["tool_uses"]], "tool_results": len(api["tool_results"])},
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
        s.save("t4", st, o, {"tool_result_lengths": [len(r) for r in results], "process_samples": s.process_history[-1]})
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
    "    def do_POST(self):\n        body = json.loads(self.rfile.read(int(self.headers.get(\"Content-Length\") or 0)) or b\"{}\")",
    "    def do_POST(self):\n        print(\"MCP_POST\", flush=True)\n        body = json.loads(self.rfile.read(int(self.headers.get(\"Content-Length\") or 0)) or b\"{}\")",
).replace(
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
    assert "add_numbers" in MCP2 and "always_fails" in MCP2 and "MCP_POST" in MCP2
    st = s.start_stack()
    task = s.task_container(stub=MCP2)
    try:
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:mcp]] Use the task's MCP tools.", mcp=check.MCP_SERVERS)
        reqs = [r for r in s.model_requests(t0) if r.get("scenario") == "mcp_full"]
        api = s.api_evidence(reqs)
        bridge_tools = [item.get("name") for item in api["tool_uses"]]
        calls = []
        for item in api["tool_uses"]:
            if item.get("name") == "tool_call":
                calls.extend(call.get("name", "") for call in (item.get("input") or {}).get("calls", []))
        mcp_results = [item["text"] for item in api["tool_results"]]
        mcp_results_text = "\\n".join(mcp_results)
        mcp_at_done = sh("docker", "logs", task).stdout.splitlines()
        await wait_idle(st, 2)
        mcp_after_wait = sh("docker", "logs", task).stdout.splitlines()
        mcp_post_count = sum("MCP_POST" in line for line in mcp_at_done)
        mcp_post_count_later = sum("MCP_POST" in line for line in mcp_after_wait)
        s.save("t5", st, o, {"api_evidence": api, "bridge_tools_used": bridge_tools,
                           "mcp_tools_called": calls, "mcp_tool_results": mcp_results,
                           "mcp_posts_at_done": mcp_post_count, "mcp_posts_after_wait": mcp_post_count_later,
                           "process_samples": s.process_history[-1]})
        f = o.final_message
        s.record("t5", "Task MCP servers are discovered and their tools can be invoked",
                 "tool_search finds both task tools; tool_call invokes add_numbers(1234, 8766) and always_fails; results and error are returned",
                 {"status": o.status, "bridge_tools_used": bridge_tools, "mcp_tools_called": calls,
                  "request_kinds": o.kinds, "final_message": f[:3000], "mcp_tool_results": mcp_results_text[:3000],
                  "mcp_posts_at_done": mcp_post_count, "mcp_posts_after_wait": mcp_post_count_later},
                 {"completed": o.status == "completed", "discovered": "tool_search" in bridge_tools and
                  "tool_describe" in bridge_tools and len(calls) == 2,
                  "called_with_args": "SUM=10000" in mcp_results_text,
                  "error_surfaced": "BOOM-ERROR-41" in mcp_results_text,
                  "went_through_relay": o.kinds.get("http", 0) > 0,
                  "no_late_mcp_posts": mcp_post_count == mcp_post_count_later})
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
        api = s.api_evidence(reqs)
        s.save("t6-t7", st, o, {"api_evidence": api, "requests": reqs,
                                 "process_samples": s.process_history[-1]})
        s.record("t6", "Stream-JSON tool and final-answer handling",
                 "the real Hermes stream path makes tool calls, consumes tool results, and extracts the scripted final answer",
                 {"status": o.status, "tool_uses": api["tool_uses"], "tool_result_count": len(api["tool_results"]),
                  "final_message": o.final_message, "usage_frame": o.usage},
                 {"completed": o.status == "completed", "final_exact": o.final_message == "USAGE-DONE",
                  "tool_use_observed": bool(api["tool_uses"]), "tool_result_observed": bool(api["tool_results"]),
                  "usage_from_final_result": bool(o.models) and o.usage.get("output_tokens", 0) > 0})
        expected_usage = {"input_tokens": 10_414, "output_tokens": 210, "cache_read_tokens": 5_000}
        s.record("t7", "Hermes token usage is reported without cache double-counting",
                 f"input=10,414, output=210, cache_read=5,000; fake model supplied cache-write=344 separately",
                 {"reported": o.usage, "expected": expected_usage, "scripted_sums": sent,
                  "cache_write_tokens": sent["cache_creation_input_tokens"], "models": o.models,
                  "model_calls": len(reqs)},
                 {"five_model_calls": len(reqs) == 5,
                  "scripted_input_total": sent["input_tokens"] + sent["cache_creation_input_tokens"] + sent["cache_read_input_tokens"] == 10_414,
                  "cache_write_total": sent["cache_creation_input_tokens"] == 344,
                  "input_matches": o.usage.get("input_tokens") == expected_usage["input_tokens"],
                  "output_matches": o.usage.get("output_tokens") == expected_usage["output_tokens"],
                  "cache_read_matches": o.usage.get("cache_read_tokens") == expected_usage["cache_read_tokens"]})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8_deadline(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        limit = 30.0
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:deadline]] Long task.", timeout=limit)
        serve_after, tmp_after = await wait_idle(st, 3)
        task_after = procs(task)
        s.save("t8-deadline", st, o, {"serve_procs": serve_after, "task_procs": task_after,
                                        "process_samples": s.process_history[-1]})
        late = [r for r in s.model_requests(t1) if r.get("method") == "POST"]
        cleanup = home_cleanup_observation(st, serve_after, tmp_after)
        s.record("t8a", "Deadline terminates the process cleanly",
                 f"with a {limit:.0f} s limit the harness stops Hermes before the deadline, sends done with a final message, "
                 "and no Hermes process or task command survives",
                 {"status": o.status, "reason": o.reason, "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:600],
                  "usage": o.usage, "serve_procs": serve_after, "serve_tmp": tmp_after, "task_procs": task_after,
                  "cleanup": cleanup, "model_requests_after_done": len(late)},
                 {"done_before_deadline": o.status == "completed" and t1 - t0 < limit,
                  "has_partial_answer": bool(o.final_message.strip()),
                  "no_hermes_left": cleanup["no_hermes_process"],
                  "task_command_killed": not any("sleep 600" in p for p in task_after),
                  "home_removed_or_documented_retention": cleanup["removed_or_documented_fail_closed_retention"],
                  "no_late_model_calls": not late})
        result_observed = bool(o.models)
        usage_present = any(value > 0 for value in o.usage.values())
        s.record("t8a-usage", "Deadline-stop usage follows verified result availability",
                 "report nonzero usage only if Hermes emitted a verified result; do not fabricate counts after an interrupted call",
                 {"usage": o.usage, "models": o.models, "verified_result_observed": result_observed},
                 {"usage_when_result_observed": not result_observed or o.usage.get("output_tokens", 0) > 0,
                  "no_fabricated_usage_without_result": result_observed or not usage_present})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8_cancel(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        # Leave enough startup margin for Hermes to receive the first scripted turn
        # and enter the deliberately delayed second model response before PLE sends cancel.
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:cancel]] Long task.", cancel_after=30)
        # The deterministic endpoint emits keepalive pings every five seconds;
        # observe beyond one full ping interval so socket-close evidence is not
        # missed merely because cancellation landed just before the next ping.
        serve_after, tmp_after = await wait_idle(st, 8)
        task_after = procs(task)
        s.save("t8-cancel", st, o, {"serve_procs": serve_after, "task_procs": task_after,
                                      "process_samples": s.process_history[-1]})
        requests_during = s.model_requests(t0, time.time())
        late = [r for r in requests_during if r.get("t", 0) > t1 and r.get("method") == "POST"]
        cleanup = home_cleanup_observation(st, serve_after, tmp_after)
        stream_notes = [r for r in requests_during if r.get("note") and "closed" in r["note"]]
        egress_events = []
        for line in st.logs("egress").decode("utf-8", "replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("host") or event.get("kind") in {"cut", "error"}:
                egress_events.append(event)
        slow_request = next((r for r in requests_during
                             if r.get("method") == "POST" and r.get("scenario") == "cancel"
                             and r.get("turn") == 1), None)
        slow_allowed = next((i for i, e in enumerate(egress_events)
                             if e.get("kind") == "allowed" and e.get("method") == "POST"
                             and e.get("t", 0) >= (slow_request or {}).get("t", float("inf")) - 1), None)
        proxy_closed_slow_stream = bool(slow_allowed is not None and any(
            e.get("kind") == "closed" and e.get("host") == egress_events[slow_allowed].get("host")
            and e.get("port") == egress_events[slow_allowed].get("port")
            and e.get("t", 0) >= egress_events[slow_allowed].get("t", 0)
            for e in egress_events[slow_allowed + 1:]))
        s.record("t8b", "Cancellation terminates the process cleanly",
                 "done within the cancel grace with the partial answer; no Hermes process left; foreground task command killed",
                 {"status": o.status, "reason": o.reason, "done_after_cancel": o.done_after_cancel,
                  "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:400], "usage": o.usage,
                  "serve_procs": serve_after, "serve_tmp": tmp_after, "task_procs": task_after,
                  "cleanup": cleanup, "closed_model_stream_notes": stream_notes,
                  "model_request_events": [{k: r.get(k) for k in ("seq", "method", "scenario", "turn", "note", "t")}
                                           for r in requests_during],
                  "egress_model_stream_closed": proxy_closed_slow_stream,
                  "endpoint_observed_client_close": bool(stream_notes),
                  "egress_events": egress_events[-12:],
                  "model_requests_after_done": len(late)},
                 {"done_in_grace": o.done_after_cancel, "has_partial_answer": "PARTIAL-BEFORE-CANCEL" in o.final_message,
                  "no_hermes_left": cleanup["no_hermes_process"],
                  "foreground_killed": not any("sleep 600" in p for p in task_after),
                  "home_removed_or_documented_retention": cleanup["removed_or_documented_fail_closed_retention"],
                  "cancelled_model_stream_closed": proxy_closed_slow_stream,
                  "no_late_model_calls": not late},
                 notes="the detached 'sleep 731' in task_procs is reported for information: the task container belongs to the evaluator")
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t8c_deadline_mid_reply(s: Suite):
    st = s.start_stack()
    task = s.task_container()
    try:
        limit = 30.0
        rl, o, t0, t1 = await s.run_task(st, task, "[[P5:slow]] Think for a long time.", timeout=limit)
        serve_after, tmp_after = await wait_idle(st, 3)
        observed_until = time.time()
        notes = [r for r in s.model_requests(t0) if r.get("note")]
        closed = [round(r["t"] - t1, 1) for r in notes if "closed" in r["note"]]
        cleanup = home_cleanup_observation(st, serve_after, tmp_after)
        s.save("t8-deadline-mid-reply", st, o, {"serve_procs": serve_after,
                                                "cleanup": cleanup,
                                                "process_samples": s.process_history[-1]})
        s.record("t8c", "Deadline during a long model reply terminates the process cleanly",
                 "harness sends done before the deadline and closes the in-flight model stream; no Hermes process remains",
                 {"status": o.status, "elapsed_s": round(t1 - t0, 1), "final_message": o.final_message[:300],
                  "serve_procs": serve_after, "serve_tmp": tmp_after, "cleanup": cleanup,
                  "model_stream_closed_s_after_done": closed, "watched_s_after_done": round(observed_until - t1, 1)},
                 {"done_before_deadline": t1 - t0 < limit, "model_stream_closed": bool(closed),
                  "no_hermes_left": cleanup["no_hermes_process"],
                  "home_removed_or_documented_retention": cleanup["removed_or_documented_fail_closed_retention"]})
    finally:
        sh("docker", "rm", "-f", task)
        st.stop()


async def t9_t10_isolation(s: Suite):
    st = s.start_stack()
    task_a, task_b = s.task_container(), s.task_container()
    try:
        baseline = procs(st.serve)
        rl, oa, a0, a1 = await s.run_task(st, task_a, "[[P5:iso-a]] Create state.")
        mid_procs, mid_tmp = await wait_idle(st, 2)
        a_requests = s.model_requests(a0, a1)
        rl, ob, b0, b1 = await s.run_task(st, task_b, "[[P5:iso-b]] Look for state.")
        end_procs, end_tmp = await wait_idle(st, 3)
        cleanup_mid = home_cleanup_observation(st, mid_procs, mid_tmp)
        cleanup_end = home_cleanup_observation(st, end_procs, end_tmp)
        s.save("t9-t10", st, ob, {"outcome_a": check.outcome_record(oa),
                                  "task_a_requests": a_requests,
                                  "task_b_requests": s.model_requests(b0, b1),
                                  "process_history": s.process_history[-2:],
                                  "cleanup_mid": cleanup_mid, "cleanup_end": cleanup_end,
                                  "baseline": baseline, "mid": mid_procs, "end": end_procs, "tmp": [mid_tmp, end_tmp]})
        s.record("t9", "Separate tasks get isolated Hermes homes",
                 "a skill and todo created by task A are invisible to task B in the same serve process; A's home is removed",
                 {"a_final": oa.final_message[:800], "b_final": ob.final_message[:800], "tmp_between": mid_tmp,
                  "tmp_after": end_tmp, "cleanup_mid": cleanup_mid, "cleanup_end": cleanup_end},
                 {"a_created_state": "p5-leak-canary" in oa.final_message or "p5-leak-canary" in json.dumps(a_requests),
                  "both_completed": oa.status == ob.status == "completed",
                  "skill_not_leaked": "leaked_skill=False" in ob.final_message,
                  "todo_not_leaked": "p5-todo-from-task-a" not in ob.final_message,
                  "homes_removed_or_documented_retention": cleanup_mid["removed_or_documented_fail_closed_retention"] and cleanup_end["removed_or_documented_fail_closed_retention"]})
        after = [r for r in s.model_requests(b1 + 1) if r.get("method") == "POST"]
        egress = st.logs("egress").decode("utf-8", "replace").splitlines()
        baseline_pids, mid_pids, end_pids = pid_set(baseline), pid_set(mid_procs), pid_set(end_procs)
        s.record("t10", "No subprocesses or relay requests remain after task termination",
                 "serve process identities return to baseline; no Hermes PID/PGID or model/MCP request survives done",
                 {"baseline_procs": baseline, "procs_after_a": mid_procs, "procs_after_b": end_procs,
                  "baseline_pids": sorted(baseline_pids), "pids_after_a": sorted(mid_pids),
                  "pids_after_b": sorted(end_pids), "model_requests_after_done": len(after),
                  "egress_tail": egress[-4:]},
                 {"same_process_count_after_a": len(mid_procs) == len(baseline),
                  "same_process_count_after_b": len(end_procs) == len(baseline),
                  "no_new_pid_after_a": mid_pids <= baseline_pids,
                  "no_new_pid_after_b": end_pids <= baseline_pids,
                  "no_late_model_calls": not after},
                 notes="t8a/t8b also check for survivors after deadline and cancellation")
    finally:
        serve_host_before = docker_processes(st.serve)
        task_a_host_before, task_b_host_before = docker_processes(task_a), docker_processes(task_b)
        host_hermes_before = host_hermes_processes()
        serve_host_pids = pid_set(serve_host_before)
        task_host_pids = pid_set(task_a_host_before + task_b_host_before)
        host_before_pids = pid_set(host_hermes_before)
        unrelated_before = host_before_pids - serve_host_pids - task_host_pids
        container_identities = {
            identity for row in serve_host_before + task_a_host_before + task_b_host_before
            if (identity := process_identity(row)) is not None
        }
        sh("docker", "rm", "-f", task_a, task_b)
        st.stop()
        host_hermes_after = host_hermes_processes()
        host_after_pids = pid_set(host_hermes_after)
        host_after_rows = host_processes()
        host_after_identities = {identity for row in host_after_rows
                                 if (identity := process_identity(row)) is not None}
        surviving_container_identities = sorted(container_identities & host_after_identities)
        container_gone = sh("docker", "inspect", st.serve).returncode != 0
        task_a_gone = sh("docker", "inspect", task_a).returncode != 0
        task_b_gone = sh("docker", "inspect", task_b).returncode != 0
        s.record("t10-teardown", "PLE teardown leaves no adapter-owned Hermes process",
                 "capture Docker host PIDs/PGIDs before teardown; remove the stack; no adapter process survives and unrelated baseline processes remain",
                 {"serve_processes_before_teardown": serve_host_before,
                  "task_a_processes_before_teardown": task_a_host_before,
                  "task_b_processes_before_teardown": task_b_host_before,
                  "host_hermes_before": host_hermes_before,
                  "host_hermes_after": host_hermes_after,
                  "surviving_container_process_identities": surviving_container_identities,
                  "serve_container_removed": container_gone, "task_a_removed": task_a_gone,
                  "task_b_removed": task_b_gone},
                 {"docker_host_process_identity_captured": bool(serve_host_before),
                  "serve_container_removed": container_gone,
                  "task_containers_removed": task_a_gone and task_b_gone,
                  "no_container_process_identity_after_teardown": not surviving_container_identities,
                  "no_adapter_hermes_after_teardown": not (serve_host_pids & host_after_pids),
                  "no_unrelated_hermes_terminated": unrelated_before <= host_after_pids})


TESTS = {"t1": t1_install, "t2": t2_shell, "t3": t3_files, "t4": t4_large, "t5": t5_mcp,
         "t6": t6_t7_stream_usage, "t8a": t8_deadline, "t8b": t8_cancel, "t8c": t8c_deadline_mid_reply,
         "t9": t9_t10_isolation}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--model-log", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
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
    request_path = pathlib.Path(a.model_log)
    requests = [json.loads(line) for line in request_path.read_text().splitlines()] if request_path.exists() else []
    model_posts = [r for r in requests if r.get("method") == "POST" and r.get("scenario")]
    required_ids = {"t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8a", "t8a-usage", "t8b", "t8c", "t9", "t10", "t10-teardown"}
    completed_ids = {r.get("id") for r in s.results}
    summary = {
        "format": "hermes-ple-phase6.5-runtime-acceptance-v1",
        "environment": {"python": sys.version, "platform": sys.platform,
                        "ple_benchmark": str(PLE), "submission": str(ENTRY),
                        "hermes_pin_checkout": str(HERMES_PIN)},
        "hermes_pin_expected": "a6a705983d77be85fa50121eb5f7768f4f6c321d",
        "first_model_request": ({"seq": model_posts[0].get("seq"), "t": model_posts[0].get("t"),
                                 "path": model_posts[0].get("path"), "scenario": model_posts[0].get("scenario"),
                                 "turn": model_posts[0].get("turn"),
                                 "model": model_posts[0].get("body", {}).get("model"),
                                 "reply": model_posts[0].get("reply")}
                                if model_posts else None),
        "model_post_count": len(model_posts),
        "results": s.results,
        "required_result_ids": sorted(required_ids),
        "missing_result_ids": sorted(required_ids - completed_ids),
        "accepted": required_ids.issubset(completed_ids) and all(r.get("result") == "PASS" for r in s.results),
    }
    (s.out / "phase6.5-runtime-results.json").write_text(json.dumps(summary, indent=2, default=str))
    print(json.dumps({r["id"]: r["result"] for r in s.results}))
    if not summary["accepted"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
