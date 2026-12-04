"""Check repo-local plugin discovery using the desktop's bundled app-server, in a disposable profile."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import queue
import re
import time
import uuid
from contextlib import contextmanager, ExitStack
import shutil
import stat
from http.server import ThreadingHTTPServer


from codex_model import LocalTurn


@contextmanager
def disposable_profile(parent):
    folder = Path(tempfile.mkdtemp(prefix="cue-host-", dir=parent)).resolve()
    try:
        yield str(folder)
    finally:
        assert folder.parent == parent.resolve() and folder.name.startswith("cue-host-")

        def clear_readonly(function, path, error):
            # Git creates read-only pack/index files on Windows. Only change an
            # ordinary file inside this generated profile, never a reparse point.
            file = Path(path)
            info = file.lstat()
            attributes = getattr(info, "st_file_attributes", 0)
            if (os.name == "nt" and stat.S_ISREG(info.st_mode) and file.resolve().is_relative_to(folder)
                    and attributes & stat.FILE_ATTRIBUTE_READONLY and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                file.chmod(info.st_mode | stat.S_IWRITE)
                function(path)
                return
            raise error[1]

        for attempt in range(30):
            try:
                shutil.rmtree(folder, onerror=clear_readonly)
                break
            except PermissionError:
                if attempt == 29:
                    raise
                time.sleep(0.25)


@contextmanager
def host_process(*args, **kwargs):
    proc = subprocess.Popen(*args, **kwargs)
    try:
        yield proc
    finally:
        # The bundled host may still be updating its plugin cache when stdin closes.
        # End its own process tree before releasing the disposable Windows profile.
        if proc.poll() is None and os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
        proc.stdin.close()


def run(binary, a, b, task=None, investigate=False, detach=False, compact=False):
    with disposable_profile(a.parent) as folder, ExitStack() as restore:
        profile = Path(folder)
        trust = "\n".join(
            "[projects." + json.dumps(str(p)) + ']\ntrust_level = "trusted"\n' for p in (a, b)
        )
        local = ThreadingHTTPServer(("127.0.0.1", 0), LocalTurn)
        local.investigate, local.project, local.key = investigate, a, uuid.uuid4().hex
        local.calls, local.report, local.failure = {}, None, None
        local.compact = compact
        threading.Thread(target=local.serve_forever, daemon=True).start()
        config = (
            'model_provider="fixture"\nmodel="cue-host-fixture"\n[model_providers.fixture]\nname="fixture"\nwire_api="responses"\nbase_url="http://127.0.0.1:'
            + str(local.server_port)
            + '/v1"\n'
        )
        binding = json.loads((a / "plugins/cue-antigravity/binding.json").read_bytes())
        package = binding["package"]
        plugin_id = package + "@" + binding["marketplace"]
        plugin_key = json.dumps(plugin_id)
        fixture_policy = "".join(
            "[plugins." + plugin_key + ".mcp_servers.cue.tools." + tool + ']\napproval_mode="approve"\n'
            for tool in ["delegate", "consult", "wait", "result"]
        )
        if investigate or detach:
            repo_settings = a / ".codex/config.toml"
            original = repo_settings.read_bytes()
            restore.callback(repo_settings.write_bytes, original)
            repo_settings.write_bytes(original + b"\n" + fixture_policy.encode())
        (profile / "config.toml").write_text(config + trust, encoding="utf8")
        env = {
            **os.environ,
            "CODEX_HOME": folder,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "protocol.allow",
            "GIT_CONFIG_VALUE_0": "never",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "NO_PROXY": "localhost,127.0.0.1",
        }
        with host_process(
            [binary, "app-server", "--stdio"],
            cwd=a,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf8",
        ) as proc:
            replies = queue.Queue()

            def read():
                for line in proc.stdout:
                    replies.put(json.loads(line))
                replies.put(None)

            threading.Thread(target=read, daemon=True).start()
            seq = 0
            messages = []

            def observe(msg):
                if msg.get("method") == "item/completed":
                    p = msg["params"]
                    if p["item"]["type"] == "agentMessage":
                        messages.append((p["threadId"], p["item"]["text"]))

            def send(msg):
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()

            def client_request(msg):
                params = msg.get("params", {})
                if msg["method"] == "item/commandExecution/requestApproval":
                    command = params.get("command", "")
                    expected = "git diff --no-ext-diff -- target.py"
                    root = params.get("cwd", "")
                    wrapper = re.fullmatch(r'"([^"]+)" -Command (.+)', command)
                    trusted_shell = False
                    if wrapper:
                        shell = Path(wrapper[1].replace("\\\\", "\\")).resolve()
                        bundled = Path(os.environ["ProgramFiles"]) / "WindowsApps"
                        trusted_shell = (
                            shell.is_relative_to(bundled)
                            and shell.name.lower() == "pwsh.exe"
                            and shell.relative_to(bundled)
                            .parts[0]
                            .startswith("OpenAI.CodexPrimaryRuntime.")
                            and wrapper[2] in (expected, "'" + expected + "'", '"' + expected + '"')
                        )
                    if Path(root).resolve() == a and (command == expected or trusted_shell):
                        send({"id": msg["id"], "result": {"decision": "accept"}})
                        return
                    print("Unexpected fixture command:", repr(command), repr(root), flush=True)
                else:
                    print("Host request:", msg["method"], flush=True)
                send(
                    {
                        "id": msg["id"],
                        "error": {"code": -32601, "message": "Unsupported fixture request"},
                    }
                )

            def call(name, params):
                nonlocal seq
                seq += 1
                send({"id": seq, "method": name, "params": params})
                deadline = time.monotonic() + 45
                while True:
                    msg = replies.get(timeout=max(0.01, deadline - time.monotonic()))
                    if msg is None:
                        raise RuntimeError("app-server exited")
                    observe(msg)
                    if msg.get("method") in ("error", "turn/completed"):
                        issue = msg.get("params", {}).get("error") or msg.get("params", {}).get(
                            "turn", {}
                        ).get("error")
                        if issue:
                            print("Host turn:", issue, flush=True)
                    if msg.get("id") == seq and "method" not in msg:
                        if "error" in msg:
                            raise RuntimeError(msg["error"])
                        return msg["result"]
                    if "id" in msg and "method" in msg:
                        client_request(msg)

            try:
                init = call(
                    "initialize",
                    {
                        "clientInfo": {"name": "cue-acceptance", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                )
                send({"method": "initialized", "params": {}})
                print("app-server", init.get("userAgent"), flush=True)
                collected = None
                for path in (a, b):
                    catalog = call("plugin/list", {"cwds": [str(path)]})
                    locations = [
                        (
                            m.get("name"),
                            [
                                (p.get("name"), p.get("installed"), p.get("enabled"))
                                for p in m.get("plugins", [])
                                if p.get("name") == package
                            ],
                        )
                        for m in catalog.get("marketplaces", [])
                        if any(p.get("name") == package for p in m.get("plugins", []))
                    ]
                    print(path.name, "catalog:", locations, flush=True)
                    if path == a:
                        call("plugin/reconcile", {"reason": "project-scoped acceptance"})
                        call("mcpServerStatus/list", {"detail": "full"})
                    thread = call(
                        "thread/start",
                        {
                            "cwd": str(path),
                            "environments": [{"environmentId": "local", "cwd": str(path)}],
                            "ephemeral": True,
                            "approvalPolicy": "on-request",
                            "sandbox": "read-only",
                        },
                    )["thread"]["id"]
                    if path == a:
                        call(
                            "turn/start",
                            {
                                "threadId": thread,
                                "input": [
                                    {
                                        "type": "mention",
                                        "name": "Cue Antigravity",
                                        "path": "plugin://" + plugin_id,
                                    },
                                    {
                                        "type": "text",
                                        "text": "Ative o plugin para a verificação local.",
                                        "text_elements": [],
                                    },
                                ],
                            },
                        )
                    for attempt in range(12):
                        servers = call("mcpServerStatus/list", {"threadId": thread, "detail": "full"})
                        cue = [s for s in servers["data"] if "cue" in s["name"]]
                        tools = sorted(cue[0]["tools"]) if cue else []
                        if tools or path == b:
                            break
                        time.sleep(0.5)
                    if path == a and not tools:
                        print("Server state:", cue, flush=True)
                    print(path.name, "tools:", tools, flush=True)
                    if path == b:
                        assert not tools
                        continue
                    assert set(tools) == {"info", "consult", "delegate", "await_result", "models", "list", "status",
                                          "wait", "result", "cancel", "decision", "patch"}, tools

                    def invoke(tool, **args):
                        for attempt in range(12):
                            try:
                                response = call(
                                    "mcpServer/tool/call",
                                    {
                                        "threadId": thread,
                                        "server": cue[0]["name"],
                                        "environmentId": cue[0].get("environmentId"),
                                        "tool": tool,
                                        "arguments": args,
                                    },
                                )
                                assert not response.get("isError"), response
                                return json.loads(response["content"][0]["text"])
                            except RuntimeError as exc:
                                if "unknown MCP server" not in str(exc) or attempt == 11:
                                    raise
                                time.sleep(0.3)

                    if detach:
                        return invoke(
                            "delegate",
                            key=uuid.uuid4().hex,
                            scope="investigate",
                            goal="hold-host-close",
                            expected="fixture report",
                        )["task"]
                    if investigate:
                        deadline = time.monotonic() + 120
                        while not any(tid == thread and text == local.report for tid, text in messages):
                            if local.failure:
                                raise ValueError(local.failure)
                            if time.monotonic() >= deadline:
                                raise TimeoutError(
                                    "Chat não recebeu o parecer. Operações observadas: "
                                    + str(list(local.calls.values()))
                                )
                            try:
                                msg = replies.get(timeout=0.25)
                            except queue.Empty:
                                continue
                            if msg is None:
                                raise RuntimeError("app-server exited")
                            observe(msg)
                            if "id" in msg and "method" in msg:
                                client_request(msg)
                            if msg.get("method") in ("error", "turn/completed") and not local.report:
                                raise RuntimeError(local.failure or str(msg["params"])[:600])
                        print("Chat recebeu item agentMessage:", local.report, flush=True)
                        print("Chamadas do turno:", list(local.calls.values()), flush=True)
                        if compact:
                            assert list(local.calls.values()) == ["consult"]
                    else:
                        result = invoke("result", task=task) if task else invoke("list")
                        collected = result
                        print(
                            "Consulta da conversa:",
                            result["result"]["report"] if task else result,
                            flush=True,
                        )
                return collected
            finally:
                local.shutdown()
                local.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("--task")
    parser.add_argument("--investigate", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / ".cue-acceptance"
    run(args.binary, root / "A", root / "B", args.task, args.investigate)
