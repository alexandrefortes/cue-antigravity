"""Drive the installed stdio entry point exactly as an MCP client, without a model."""
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid


class Client:
    def __init__(self, root, package=None):
        bridge = (package or root / "plugins/cue-antigravity") / "bridge.mts"
        self.root = root.resolve()
        self.capabilities = {"roots": {}} if (bridge.parent / "runtime/host.json").is_file() else {}
        self.p = subprocess.Popen(
            ["node", str(bridge)],
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            text=True,
        )
        self.seq = 0
        self.ask(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "cue-acceptance", "version": "1"},
                "capabilities": self.capabilities,
            },
        )
        self.send({"method": "notifications/initialized"})

    def send(self, data):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **data}) + "\n")
        self.p.stdin.flush()

    def ask(self, name, args):
        self.seq += 1
        self.send({"id": self.seq, "method": name, "params": args})
        while True:
            reply = json.loads(self.p.stdout.readline())
            if reply.get("method") != "roots/list" or "id" not in reply or not self.capabilities:
                break
            self.send({"id": reply["id"], "result": {"roots": [{"uri": self.root.as_uri()}]}})
        assert reply["id"] == self.seq, reply
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def call(self, name, **args):
        res = self.ask("tools/call", {"name": name, "arguments": args})
        text = res["content"][0]["text"]
        if res.get("isError"):
            raise RuntimeError(text)
        return json.loads(text)

    def wait(self, task, terminal=("completed", "partial", "failed", "cancelled", "uncertain"), seconds=90):
        cursor = 0
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            s = self.call("wait", task=task, cursor=cursor, seconds=2)
            cursor = s.get("next_cursor") or s["cursor"]
            if s["state"] in terminal:
                return s
        raise TimeoutError("Tarefa ainda não chegou ao estado esperado: " + task)

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    c = Client(root)
    try:
        print("MCP:", [t["name"] for t in c.ask("tools/list", {})["tools"]], flush=True)
        task = c.call(
            "delegate",
            key=uuid.uuid4().hex,
            scope="investigate",
            goal="Investigue a falha do teste local.",
            expected="Parecer em português com arquivo, linha e saída do teste.",
        )["task"]
        print("task", task, flush=True)
        c.wait(task, seconds=330)
        result = c.call("result", task=task)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        sys.exit(0 if result["state"] == "completed" else 2)
    finally:
        c.close()
