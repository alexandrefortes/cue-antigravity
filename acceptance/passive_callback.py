"""Prove event-driven delivery in a client-owned Codex session, with a real installed cue.

The Codex model is a loopback fixture. Running this test delegates one read-only
investigation to the project's authenticated Antigravity account.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import ThreadingHTTPServer

from codex_model import LocalTurn, objects


class CallbackModel(LocalTurn):
    def step(self, body):
        state = self.server
        state.requests += 1
        output = next(
            (
                item["output"]
                for item in reversed(body["input"])
                if item.get("type") == "function_call_output"
            ),
            None,
        )
        if output is None:
            return {
                "id": "fc_" + uuid.uuid4().hex,
                "type": "function_call",
                "status": "completed",
                "call_id": "call_" + uuid.uuid4().hex,
                "name": "delegate",
                "namespace": "mcp__cue",
                "arguments": json.dumps(
                    {
                        "key": state.key,
                        "scope": "investigate",
                        "required_evidence": ["git", "test"],
                        "goal": "Verifique o Git e execute a suíte Docker cadastrada neste projeto.",
                        "expected": "Até três frases com o estado do Git, total de testes e resultado.",
                    }
                ),
            }
        receipt = next(item for item in objects(output) if "task" in item and "state" in item)
        message = super().step(body)
        if state.task is None:
            state.task = receipt["task"]
            message["content"][0]["text"] = "Delegação recebida."
        else:
            assert receipt["task"] == state.task and receipt["state"] == "completed"
            message["content"][0]["text"] = receipt["report"]
        return message


def read_events(stream, events):
    try:
        for line in stream:
            events.put(json.loads(line))
    finally:
        events.put(None)


def provider_cleanup(project, task, since):
    # A disposable signal source for this experiment. Only the persisted result is authoritative.
    # --since includes an event emitted before this subscriber connected.
    command = [
        "docker",
        "events",
        "--since",
        str(since),
        "--filter",
        "type=container",
        "--filter",
        "event=destroy",
        "--filter",
        "label=io.cue.project=" + project,
        "--filter",
        "label=io.cue.task=" + task,
        "--filter",
        "label=io.cue.role=temporary",
        "--format",
        "{{json .}}",
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf8") as proc:
        events = queue.Queue()
        threading.Thread(target=read_events, args=(proc.stdout, events), daemon=True).start()
        deadline = time.monotonic() + 420
        try:
            while True:
                event = events.get(timeout=max(0.01, deadline - time.monotonic()))
                if event is None:
                    raise RuntimeError("Docker encerrou a assinatura de eventos")
                labels = event["Actor"]["Attributes"]
                if labels["io.cue.project"] != project or labels["io.cue.task"] != task:
                    continue
                if "provider" in labels.get("name", "").split("-"):
                    return
        finally:
            if os.name == "nt" and proc.poll() is None:
                # Docker Desktop's launcher can hand its stdout pipe to com.docker.cli.exe.
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            elif proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=8)


def check(binary, root):
    binding = json.loads((root / "plugins/cue-antigravity/binding.json").read_bytes())
    assert Path(binding["root"]).resolve() == root and re.fullmatch(
        "[0-9a-f]{24}", binding["project"]
    )
    plugin = binding["package"] + "@" + binding["marketplace"]
    with tempfile.TemporaryDirectory(prefix="cue-callback-") as home:
        model = ThreadingHTTPServer(("127.0.0.1", 0), CallbackModel)
        model.investigate, model.key, model.task, model.requests = False, uuid.uuid4().hex, None, 0
        threading.Thread(target=model.serve_forever, daemon=True).start()
        (Path(home) / "config.toml").write_text(
            'model_provider="fixture"\nmodel="local-test"\n[model_providers.fixture]\nname="fixture"\n'
            'wire_api="responses"\nbase_url="http://127.0.0.1:'
            + str(model.server_port)
            + '/v1"\n'
            + "[projects."
            + json.dumps(str(root))
            + ']\ntrust_level="trusted"\n'
            + "[plugins."
            + json.dumps(plugin)
            + '.mcp_servers.cue.tools.delegate]\napproval_mode="approve"\n',
            encoding="utf8",
        )
        env = {
            **os.environ,
            "CODEX_HOME": home,
            "NO_PROXY": "localhost,127.0.0.1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
        }
        with subprocess.Popen(
            [binary, "app-server", "--stdio"],
            cwd=root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf8",
        ) as host:
            events = queue.Queue()
            threading.Thread(target=read_events, args=(host.stdout, events), daemon=True).start()
            seq = 0
            messages, mcp_calls = [], []

            def send(value):
                host.stdin.write(json.dumps(value) + "\n")
                host.stdin.flush()

            def until(done):
                deadline = time.monotonic() + 60
                while True:
                    msg = events.get(timeout=max(0.01, deadline - time.monotonic()))
                    if msg is None:
                        raise RuntimeError("Desktop encerrou a conexão")
                    if msg.get("method") == "item/completed":
                        item = msg["params"]["item"]
                        if item["type"] == "agentMessage":
                            messages.append((msg["params"]["threadId"], item["text"]))
                        elif item["type"] == "mcpToolCall":
                            mcp_calls.append(item["tool"])
                    if "id" in msg and "method" in msg:
                        raise RuntimeError("Interação necessária: " + msg["method"])
                    if done(msg):
                        return msg

            def call(method, params):
                nonlocal seq
                seq += 1
                send({"id": seq, "method": method, "params": params})
                reply = until(lambda m: m.get("id") == seq and "method" not in m)
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                return reply["result"]

            def turn(params):
                tid = call("turn/start", {"threadId": thread, **params})["turn"]["id"]
                done = until(
                    lambda m: m.get("method") == "turn/completed"
                    and m["params"]["turn"]["id"] == tid
                )
                if (
                    done["params"]["threadId"] != thread
                    or done["params"]["turn"]["status"] != "completed"
                ):
                    raise RuntimeError(
                        getattr(model, "failure", None) or str(done["params"]["turn"]["error"])
                    )
                return tid

            try:
                call(
                    "initialize",
                    {
                        "clientInfo": {"name": "cue-passive-test", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                )
                send({"method": "initialized", "params": {}})
                call("plugin/list", {"cwds": [str(root)]})
                call("plugin/reconcile", {"reason": "isolated callback test"})
                thread = call(
                    "thread/start",
                    {
                        "cwd": str(root),
                        "ephemeral": True,
                        "sandbox": "read-only",
                        "approvalPolicy": "on-request",
                        "environments": [{"environmentId": "local", "cwd": str(root)}],
                    },
                )["thread"]["id"]
                since = int(time.time()) - 1
                first = turn(
                    {
                        "input": [
                            {
                                "type": "mention",
                                "name": "Cue Antigravity",
                                "path": "plugin://" + plugin,
                            },
                            {
                                "type": "text",
                                "text": "Delegue a investigação.",
                                "text_elements": [],
                            },
                        ]
                    }
                )
                assert model.task and model.requests == 2
                requests_at_receipt = model.requests
                print("Recibo entregue. Tarefa", model.task, "chat", thread, flush=True)
                started = time.monotonic()
                provider_cleanup(binding["project"], model.task, since)
                elapsed = time.monotonic() - started
                assert model.requests == 2
                idle_requests = model.requests - requests_at_receipt
                servers = call("mcpServerStatus/list", {"threadId": thread, "detail": "full"})[
                    "data"
                ]
                (server,) = [
                    s
                    for s in servers
                    if "cue" in s["name"] and {"delegate", "patch", "result"} <= s["tools"].keys()
                ]
                raw = call(
                    "mcpServer/tool/call",
                    {
                        "threadId": thread,
                        "server": server["name"],
                        "environmentId": server.get("environmentId"),
                        "tool": "result",
                        "arguments": {"task": model.task},
                    },
                )
                assert not raw.get("isError"), raw
                data = json.loads(raw["content"][0]["text"])
                assert data["task"] == model.task and data["state"] == "completed", data["state"]
                result = data["result"]
                assert result["provider"]["name"] == "Antigravity ACP Server" and result["tests"]
                compact = {
                    "task": model.task,
                    "state": data["state"],
                    "report": result["report"],
                    "tests": [{"exit": test["exit"]} for test in result["tests"]],
                }
                callback = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
                second = turn(
                    {
                        "input": [],
                        "toolOutput": {
                            "namespace": "cue",
                            "name": "completion",
                            "output": callback,
                        },
                    }
                )
                assert (
                    first != second
                    and messages[-1] == (thread, result["report"])
                    and model.requests == 3
                )
                print(
                    json.dumps(
                        {
                            "task": model.task,
                            "same_thread": thread,
                            "turns": [first, second],
                            "provider": result["provider"],
                            "seconds_idle": round(elapsed, 1),
                            "requests_during_wait": idle_requests,
                            "wait_calls": mcp_calls.count("wait"),
                            "requests_total": model.requests,
                            "full_chars": len(raw["content"][0]["text"]),
                            "callback_chars": len(callback),
                            "test_exits": [test["exit"] for test in result["tests"]],
                            "suite": [
                                line
                                for test in result["tests"]
                                for line in test["output"].splitlines()
                                if line.startswith("Ran ")
                            ],
                        }
                    )
                )
            finally:
                host.stdin.close()
                try:
                    host.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    host.terminate()
                    host.wait(timeout=5)
                model.shutdown()
                model.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    check(args.codex, args.root.resolve(strict=True))
