"""Isolated Gemini-compatible model fixture. The client on stdio is the official Linux agy."""
import json
import os
from pathlib import Path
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
        # The checks below depend on data returned during this particular investigation.
        if "expected 42, got 17" in body:
            action = {
                "action": "final",
                "report": "Resposta do modelo local pela CLI oficial. target.py:2 devolveu 17. O teste esperava 42 e falhou.",
            }
        elif "2:     return 17" in body:
            action = {"action": "test"}
        elif "+    return 17" in body:
            action = {"action": "read", "path": "target.py"}
        else:
            action = {"action": "git"}
        response = {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": json.dumps(action, ensure_ascii=False)}],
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
    settings = json.loads(Path("/etc/cue-settings.json").read_bytes())
    settings["modelProvider"] = "gemini"
    path = Path.home() / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings))
    env = {
        **os.environ,
        "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{local.server_port}",
        "GEMINI_API_KEY": "offline-cue-fixture-only",
        "NO_PROXY": "127.0.0.1,localhost",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
    }
    sys.exit(subprocess.run(["agy", *sys.argv[1:]], env=env).returncode)
