"""Verify a fresh local Desktop session and the identity of its native MCP queue."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time


def desktop_env(profile=None, local_only=False):
    env = dict(os.environ)
    if profile:
        env["CODEX_HOME"] = str(profile)
    if local_only:
        env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file", GCM_INTERACTIVE="Never",
                   HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="localhost,127.0.0.1")
    return env


@contextmanager
def session(binary, root, profile=None, *, local_only=False):
    env = desktop_env(profile, local_only)
    proc = subprocess.Popen([str(binary), "app-server", "--stdio"], cwd=root, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8")
    replies = queue.Queue()

    def receive():
        try:
            with proc.stdout:
                for line in proc.stdout:
                    replies.put(json.loads(line))
        finally:
            replies.put(None)

    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    serial = 0

    def send(data):
        proc.stdin.write(json.dumps(data) + "\n")
        proc.stdin.flush()

    def call(method, params):
        nonlocal serial
        serial += 1
        send({"id": serial, "method": method, "params": params})
        deadline = time.monotonic() + 90
        while True:
            reply = replies.get(timeout=max(.01, deadline-time.monotonic()))
            if reply is None:
                raise RuntimeError("app-server encerrou durante " + method)
            if "id" in reply and "method" in reply:
                raise RuntimeError("O host requer decisão: " + reply["method"])
            if reply.get("id") == serial:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']}")
                return reply["result"]

    try:
        call("initialize", {"clientInfo": {"name": "cue-project-acceptance", "version": "1"},
                            "capabilities": {"experimentalApi": True}})
        send({"method": "initialized", "params": {}})
        yield call
    finally:
        proc.stdin.close()
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(10)
        reader.join(5)


def verify(binary, root, expected_ids=None, profile=None, neighbor=None, expected_version=None, *, local_only=False):
    root = Path(root).resolve(strict=True)
    with session(binary, root, profile, local_only=local_only) as call:
        markets = call("plugin/list", {"cwds": [str(root)]})["marketplaces"]
        neighbor_record = None
        if neighbor:
            entries = [p for m in markets if m.get("path") and Path(m["path"]).is_relative_to(root)
                       for p in m["plugins"] if p["name"] == neighbor]
            assert len(entries) == 1, ("plugin ausente ou ambíguo no catálogo do projeto", neighbor)
            entry = entries[0]
            neighbor_record = {k:entry.get(k) for k in ("id","installed","enabled","availability")}
            assert neighbor_record["availability"] == "AVAILABLE", neighbor_record
        tid = call("thread/start", {"cwd": str(root), "ephemeral": True, "sandbox": "read-only",
                                    "approvalPolicy": "on-request",
                                    "environments": [{"environmentId": "local", "cwd": str(root)}]})["thread"]["id"]
        servers = call("mcpServerStatus/list", {"threadId": tid, "detail": "full"})["data"]
        candidates = [s for s in servers if s["name"] == "cue" and s.get("tools")]
        if expected_ids is None:
            assert not candidates, "Cue carregado no projeto de controle"
            if neighbor_record and neighbor_record["enabled"] and entry.get("source", {}).get("type") == "local":
                source = Path(entry["source"]["path"]).resolve(strict=True)
                assert source.is_relative_to(root)
                manifest = source / "mcp.json"
                if manifest.is_file():
                    names = json.loads(manifest.read_bytes()).get("mcpServers", {})
                    neighbor_record["mcp_tools"] = {s["name"]: sorted(s["tools"]) for s in servers if s["name"] in names}
            return {"root": str(root), "thread": tid, "cue_tools": 0, "neighbor": neighbor_record}
        assert len(candidates) == 1, ("servidores Cue ativos", len(candidates))
        server = candidates[0]

        def invoke(tool):
            for attempt in range(15):
                try:
                    result = call("mcpServer/tool/call", {"threadId": tid, "server": server["name"],
                                  "environmentId": server.get("environmentId"), "tool": tool, "arguments": {}})
                    break
                except RuntimeError as exc:
                    # Desktop advertises tools while its thread-specific MCP server is still starting.
                    if "unknown MCP server" not in str(exc) or attempt == 14:
                        raise
                    time.sleep(.4)
            if result.get("isError"):
                raise RuntimeError(result["content"][0]["text"])
            return json.loads(result["content"][0]["text"])

        ids = sorted(task["task"] for task in invoke("list"))
        assert ids == sorted(expected_ids), {"expected": sorted(expected_ids), "observed": ids}
        info = invoke("info")
        source = root / "plugins/cue-antigravity"
        binding = json.loads((source / "binding.json").read_bytes())
        assert info["project"] == binding["project"] and Path(binding["root"]).resolve() == root
        loaded = Path(info["loaded_package"]).resolve(strict=True)
        cache = Path(profile or os.environ.get("CODEX_HOME", Path.home()/".codex")) / "plugins/cache"
        assert loaded.parent.parent.parent == cache.resolve() and loaded.parent.name == binding["package"]
        assert loaded.parent.parent.name == binding["marketplace"]
        hashes = {}
        for rel in ("bridge.mts", "skills/investigar/SKILL.md", "plugin.json", "binding.json", "mcp.json"):
            data = (source / rel).read_bytes()
            assert data == (loaded / rel).read_bytes(), ("cache divergente", rel)
            hashes[rel] = hashlib.sha256(data).hexdigest()
        matches = []
        for catalog in [root / ".agents/plugins/marketplace.json", root / ".claude-plugin/marketplace.json"]:
            if catalog.is_file():
                market = json.loads(catalog.read_bytes())
                if market["name"] == binding["marketplace"]:
                    matches.extend(p["source"]["path"] for p in market["plugins"] if p["name"] == binding["package"])
        if expected_version is None:
            release = Path(__file__).resolve().parents[1] / "plugin/plugin.json"
            expected_version = json.loads(release.read_bytes())["version"]
        versions = {"bridge": info["bridge_version"], "service": info["service_version"],
                    "installed": json.loads((source / "plugin.json").read_bytes())["version"],
                    "cache": loaded.name}
        assert matches == ["./plugins/cue-antigravity"], matches
        assert set(versions.values()) == {expected_version}, {"expected": expected_version, **versions}
        return {"root": str(root), "thread": tid, "ids": ids, "source": matches[0],
                "cache": str(loaded), "sha256": hashes, "version": expected_version,
                "bridge_version": info["bridge_version"], "service_version": info["service_version"], "neighbor": neighbor}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--expected-ids", type=Path, help="JSON array. Omit for a project without Cue.")
    parser.add_argument("--neighbor")
    parser.add_argument("--expected-version", help="Version required from the installed package, its cache, and MCP info.")
    opts = parser.parse_args()
    ids = json.loads(opts.expected_ids.read_bytes()) if opts.expected_ids else None
    print(json.dumps(verify(opts.codex, opts.root, ids, opts.profile, opts.neighbor, opts.expected_version),
                     ensure_ascii=False))
