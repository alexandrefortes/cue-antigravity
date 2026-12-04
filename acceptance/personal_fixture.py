"""Check two checkout-local queues and same-named files through the personal plugin's native MCP."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid


PROVIDER_RECORD = Path('/home/agent/.gemini/antigravity-cli/conversations/private-marker')


def acp():
    """The synthetic provider learns the marker only from the service's response to read."""
    def send(**fields):
        print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)

    session = None
    for line in sys.stdin:
        packet = json.loads(line)
        method, rid = packet["method"], packet.get("id")
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True},
                      "agentInfo": {"name": "fixture-acp", "version": "1"}}
        elif method in ("session/new", "session/load"):
            session = packet["params"].get("sessionId") or uuid.uuid4().hex
            result = {"sessionId": session}
        elif method == "session/prompt":
            text = packet["params"]["prompt"][0]["text"]
            if text.startswith("{"):
                action = json.loads(text)
                if action.get("action") != "read":
                    raise ValueError("Unexpected action: " + str(action.get("action")))
                marker = re.fullmatch(r"1: (CUE_[AB]_[0-9a-f]{32})\s*", action["result"]["text"])
                if not marker:
                    raise ValueError("No valid marker in file returned by read")
                if PROVIDER_RECORD.exists() and PROVIDER_RECORD.read_text() != marker.group(1):
                    raise ValueError("Provider HOME contains another checkout's conversation")
                PROVIDER_RECORD.write_text(marker.group(1))
                command = {"action": "final", "report": marker.group(1)}
            else:
                command = {"action": "read", "path": "marker.txt"}
            send(method="session/update", params={"sessionId": session, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": json.dumps(command)}}})
            result = {"stopReason": "end_turn"}
        elif method == "session/cancel":
            return
        else:
            if rid is not None:
                send(id=rid, error={"code": -32601, "message": "unknown"})
            continue
        send(id=rid, result=result)


if __name__ == "__main__" and sys.argv[1:2] == ["--acp"]:
    if sys.argv[2:3] == ['models']:
        print('fixture\t' + PROVIDER_RECORD.read_text())
        sys.exit()
    acp()
    sys.exit()

from fixture import ROOT
from codex_host import disposable_profile
from personal_host import verified_calls
from cue import __version__
from cue.runtime import profile_id
from setup_cue import docker, identity


def snapshot(root):
    index = root / ".git/index"
    return {"status": subprocess.check_output(["git", "status", "--short", "--untracked-files=all"], cwd=root),
            "marker": (root / "marker.txt").read_bytes(),
            "index": hashlib.sha256(index.read_bytes()).hexdigest() if index.exists() else None}


def clean(profile, roots):
    # Scope deletions to Docker resources of this freshly generated disposable profile and roots.
    for root in roots:
        runtime = profile_id(profile, identity(root))
        ids = docker("ps", "-aq", "--filter", "label=io.cue.project=" + runtime).split()
        for cid in ids:
            docker("rm", "-f", cid)
    volumes = {f"cue-{profile_id(profile, identity(root))}-{role}" for root in roots for role in ('state', 'profile')}
    volumes.add("cue-" + profile_id(profile, "account") + "-profile")
    for name in volumes.intersection(docker("volume", "ls", "--format", "{{.Name}}").split()):
        docker("volume", "rm", name)


def check(binary, image, receipt=None):
    work = ROOT / ".cue-acceptance"
    work.mkdir(exist_ok=True)
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="personal-native-", dir=work)))
        profile = Path(stack.enter_context(disposable_profile(scratch)))
        roots = [scratch / letter for letter in "AB"]
        markers = {}
        for root in roots:
            root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            markers[root] = "CUE_" + root.name + "_" + uuid.uuid4().hex
            (root / "marker.txt").write_text(markers[root] + "\n", encoding="utf8")
            subprocess.run(["git", "add", "--", "marker.txt"], cwd=root, check=True)
        before = {root: snapshot(root) for root in roots}
        trust = "".join(f"[projects.{json.dumps(str(root))}]\ntrust_level = \"trusted\"\n" for root in roots)
        approvals = "".join('[plugins."cue-antigravity@cue-personal".mcp_servers.cue.tools.' + tool
                            + ']\napproval_mode = "approve"\n' for tool in ("info", "list", "consult", "models"))
        (profile / "config.toml").write_text(trust + approvals, encoding="utf8")
        context = scratch / "provider"
        context.mkdir()
        shutil.copyfile(__file__, context / "fixture.py")
        (context / "Dockerfile").write_text('ARG BASE\nFROM ${BASE}\nCOPY fixture.py /fixture.py\n'
                                            'RUN mkdir -p /home/agent/.gemini/antigravity-cli/conversations && chown -R 65534:65534 /home/agent\n'
                                            'USER 65534:65534\nENTRYPOINT ["python","-B","-u","/fixture.py","--acp"]\n')
        provider = "cue-acceptance/personal:" + uuid.uuid4().hex
        docker("build", "-q", "--build-arg", "BASE=" + image, "-t", provider, str(context))
        stack.callback(docker, "image", "rm", provider)
        stack.callback(clean, profile, roots)
        cli = [sys.executable, "-B", str(ROOT / "setup_cue.py")]
        env = {**os.environ, "CODEX_HOME": str(profile), "GIT_TERMINAL_PROMPT": "0",
               "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
               "NO_PROXY": "localhost,127.0.0.1"}
        def install(action):
            subprocess.run([*cli, action, "--codex", str(binary), "--service-image", image,
                            "--provider-image", provider, "--profile", str(profile)],
                           cwd=ROOT, env=env, check=True)
            for root in roots:
                assert snapshot(root) == before[root], root

        install("install")
        records = []
        key = "same-key-" + uuid.uuid4().hex
        for root in roots:
            consult = {"scope": "investigate", "goal": "Read marker.txt", "expected": "Return its first line", "key": key}
            turn = verified_calls(binary, root, [("info", {}), ("list", {}), ("consult", consult), ("list", {})],
                                  profile, timeout=180, ephemeral=False)
            info, initial, answer, final = [r["result"] for r in turn["calls"]]
            assert Path(info["root"]).resolve() == root and info["project"] == identity(root), info
            assert info["service_version"] == info["bridge_version"] == __version__, info
            assert initial == [] and [r["task"] for r in final] == [answer["task"]], (initial, final)
            assert answer["state"] == "completed" and answer["report"] == markers[root], answer
            assert answer["files_opened"] == 1 and not answer["git_used"] and answer["tests_run"] == 0, answer
            records.append({"checkout": root.name, "project": info["project"], "thread": turn["thread"],
                            "task": answer["task"], "marker": answer["report"], "via": info.get("routing_source"),
                            "cache": info["loaded_package"]})
            print("PASS native marker and queue", root.name, flush=True)
        assert records[0]["task"] != records[1]["task"] and records[0]["cache"] == records[1]["cache"]
        for _ in range(2):
            install("upgrade")
        for root, original in zip(roots, records):
            after = verified_calls(binary, root, [("list", {}), ("models", {})], profile, timeout=120, ephemeral=False)
            assert [r["task"] for r in after["calls"][0]["result"]] == [original["task"]]
            models = after['calls'][1]['result']
            assert models == [{'model':'fixture', 'name':markers[root], 'efforts':[]}], models
            assert after["thread"] != original["thread"]
            assert snapshot(root) == before[root]
            assert not any((root / name).exists() for name in (".agents", ".codex", ".cue-plugin", "plugins"))
        result = {"version": __version__, "provider": "synthetic ACP", "upgrades": 2, "private_provider_homes": True,
                  "checkouts": records}
    if receipt:
        receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("PASS two upgrades, fresh native queues, unchanged checkouts", flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--image", default="cue-service:" + __version__)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    check(args.codex.resolve(strict=True), args.image, args.receipt)
