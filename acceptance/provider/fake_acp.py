"""A deterministic ACP peer, used only in the acceptance image. No Google calls."""
import json
from pathlib import Path
import sys
import time
import uuid


def send(**fields):
    record("out", fields)
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def record(direction, message):
    # Only synthetic acceptance profiles enable the two-way wire recorder.
    profile = Path("/home/agent")
    if (profile / "record-wire").is_file():
        with (profile / "wire.jsonl").open("a") as stream:
            stream.write(json.dumps([direction, message]) + "\n")


def update(session, body):
    send(
        method="session/update",
        params={
            "sessionId": session,
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": json.dumps(body)},
            },
        },
    )


sid = None
goal = ""
for line in sys.stdin:
    packet = json.loads(line)
    record("in", packet)
    method = packet["method"]
    rid = packet.get("id")
    if method == "initialize":
        result = {
            "protocolVersion": 1,
            "agentCapabilities": {"loadSession": True},
            "agentInfo": {"name": "synthetic-acp", "version": "1"},
        }
    elif method in ("session/new", "session/load"):
        sid = packet["params"].get("sessionId", uuid.uuid4().hex)
        result = {"sessionId": sid}
    elif method == "session/prompt":
        prompt = packet["params"]["prompt"][0]["text"]
        if '"goal":' in prompt.splitlines()[-1] and prompt.splitlines()[-1].startswith("{"):
            req = json.loads(prompt.splitlines()[-1])
            goal = req["goal"]
            task = req["task"]
            writes = 0
            action = {"action": "git"}
        else:
            last = json.loads(prompt)
            if goal.startswith("textual"):
                action = ({"action": "test"} if last["action"] == "git" else
                          {"action": "final", "report": "textual reply " + task})
            elif last["action"] == "git":
                assert "target.py" in last["result"]["unstaged"]
                action = {"action": "read", "path": "target.py"}
            elif last["action"] == "read":
                content = last["result"]
                assert "2:" in (content["text"] if isinstance(content, dict) else content)
                action = {"action": "test"}
            elif (
                last["action"] == "test"
                and goal.startswith(("patch", "permission"))
                and last["result"]["exit"] != 0
            ):
                action = {
                    "action": "write",
                    "path": "target.py",
                    "text": "def answer():\n    return 42\n",
                }
            elif last["action"] == "write" and last["result"] != "Write denied":
                writes += 1
                if goal == "patch-correct" and writes == 1:
                    action = {"action": "write", "path": "new.bin", "base64": "AP8B"}
                elif goal == "patch-correct" and writes == 2:
                    action = {"action": "delete", "path": "obsolete.bin"}
                else:
                    action = {"action": "test"}
            elif last["action"] == "delete":
                action = {"action": "test"}
            else:
                if goal.startswith("hold"):
                    Path("/tmp/ready").touch()
                    while not Path("/tmp/release").exists():
                        time.sleep(0.08)
                action = {
                    "action": "final",
                    "report": "fixture " + goal + " task=" + task + " target.py:2",
                }
        # Noise from an unrelated session and a stale response must never become the result.
        update("another-session", {"action": "final", "report": "WRONG-SESSION"})
        send(id=rid + 90000, result={"stopReason": "cancelled"})
        update(sid, action)
        result = {"stopReason": "end_turn"}
    elif method == "session/cancel":
        break
    else:
        send(id=rid, error={"code": -32601, "message": "unknown"})
        continue
    send(id=rid, result=result)
