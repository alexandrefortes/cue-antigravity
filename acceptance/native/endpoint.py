"""Isolated Gemini-compatible model fixture. The client on stdio is the official Linux agy."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if "generatecontent" not in self.path.lower():
            self.send_error(404)
            return
        request = json.loads(body)
        declarations = [decl for tools in request.get("tools", []) for decl in tools.get("functionDeclarations", [])]
        terminal = next((item for item in declarations if item["name"].lower() in ("run_command", "runcommand")), None)
        reader = next((item for item in declarations if item["name"] == "read_file"), None)
        responses = [part["functionResponse"] for item in request.get("contents", [])
                     for part in item.get("parts", []) if "functionResponse" in part]
        outputs = json.dumps(responses)
        sandbox_verified = all(marker in outputs for marker in ("+    return 17", "CUE_NATIVE_WORKTREE",
                                                                  "CUE_NATIVE_READONLY", "CUE_NATIVE_OFFLINE"))
        documents = [("/project/.agents/guide.md", "CUE_AGENTS_FIXTURE"),
                     ("/project/.codex/guide.md", "CUE_CODEX_FIXTURE")]
        missing = [path for path, marker in documents if marker not in outputs]
        if sandbox_verified and not missing:
            part = {"text": "CLI oficial: target.py:2 devolve 17. Git, ripgrep e as leituras confirmaram a cópia isolada."}
        elif reader and sandbox_verified and len(responses) < 3:
            fields = (reader.get("parameters") or reader.get("parametersJsonSchema") or {}).get("properties", {})
            fields = {key: key.replace("_", "").lower() for key in fields}
            part = {"functionCall": {"name": reader["name"], "args": {
                key: missing[0] if normalized in ("path", "filepath", "absolutepath", "targetfile")
                else "Read the workspace guide" for key, normalized in fields.items()
                if normalized in ("path", "filepath", "absolutepath", "targetfile", "toolsummary")
            }}}
        elif terminal and not responses:
            fields = (terminal.get("parameters") or terminal.get("parametersJsonSchema") or {}).get("properties", {})
            command = ("git diff -- target.py && rg -q 'return 17' target.py && printf 'CUE_NATIVE_WORKTREE\\n' && "
                       "test ! -w target.py && test ! -S /var/run/docker.sock && "
                       "test ! -r /home/agent/.gemini/antigravity-cli/settings.json && "
                       "printf 'CUE_NATIVE_READONLY\\n' && "
                       "if curl -s --noproxy '*' --max-time 1 "
                       f"http://127.0.0.1:{self.server.server_port}/probe >/dev/null; then exit 1; fi; "
                       "printf 'CUE_NATIVE_OFFLINE\\n'")
            values = {
                "commandline": command, "command": command, "cwd": "/project",
                "waitmsbeforeasync": 1000, "safetoautorun": True,
                "description": "Check the fixture checkout", "toolsummary": "Inspect fixture with Git",
                "requiresapproval": False, "blocking": True,
            }
            part = {"functionCall": {"name": terminal["name"], "args": {
                key: values[key.replace("_", "").lower()] for key in fields
                if key.replace("_", "").lower() in values
            }}}
        else:
            details = ""
            stderr = Path("/tmp/cue-agy.stderr").read_text(errors="replace")[-2600:]
            trace = Path("/tmp/cue-agy.trace")
            if trace.exists():
                failures = [line for line in trace.read_text(errors="replace").splitlines()
                            if any(word in line for word in ("EPERM", "sandbox-server", "execve("))]
                details += "\n".join(failures[-20:])[-4500:]
            part = {"text": "NATIVE_TOOL_UNCONFIRMED " + outputs[:1200] + "\n" + details + "\n" + stderr}
        response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [part],
                    },
                    "finishReason": "STOP",
                    "index": 0,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 10,
                "totalTokenCount": 20,
            },
        }
        sse = "streamgeneratecontent" in self.path.lower() and "alt=sse" in self.path.lower()
        packet = json.dumps(response).encode()
        if sse:
            packet = b"data: " + packet + b"\n\n"
        elif "streamgeneratecontent" in self.path.lower():
            packet = b"[" + packet + b"]"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.send_header("Content-Length", str(len(packet)))
        self.end_headers()
        self.wfile.write(packet)


if __name__ == "__main__":
    local = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    relative = Path(".gemini/antigravity-cli/settings.json")
    settings = json.loads((Path.home() / relative).read_bytes())
    settings["modelProvider"] = "gemini"
    home = Path("/tmp/cue-fixture-home")
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings))
    env = {
        **os.environ,
        "HOME": str(home),
        "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{local.server_port}",
        "GEMINI_API_KEY": "offline-cue-fixture-only",
        "NO_PROXY": "127.0.0.1,localhost",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
    }
    with open("/tmp/cue-agy.stderr", "w") as stderr:
        command = ["agy", *sys.argv[1:]]
        if shutil.which("strace"):
            command = ["strace", "-f", "-o", "/tmp/cue-agy.trace", "-e",
                       "trace=%process,%network,unshare,mount,pivot_root,umount2,sethostname,setns,prctl", *command]
        sys.exit(subprocess.run(command, env=env, stderr=stderr).returncode)
