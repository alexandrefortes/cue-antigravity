"""Request native Cue reads in a fresh Local Desktop turn using a loopback Codex model."""
import argparse
import json
import queue
import subprocess
import threading
import time
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

from codex_model import LocalTurn
from project_session import desktop_env


def tool_result(output):
    blocks = output if isinstance(output, list) else [output]
    for block in reversed(blocks):
        text = block.get("text") if isinstance(block, dict) else block
        if isinstance(text, str):
            try:
                return json.loads(text)
            except ValueError:
                continue
    raise ValueError("The Desktop returned no JSON result for Cue: " + str(output)[-700:])


class RequestedCalls(LocalTurn):
    """The fixture sees tool results only after the desktop delivers them to the chat."""
    def step(self, body):
        state = self.server
        for item in body.get("input", []):
            call_id = item.get("call_id")
            if not state.failure and item.get("type") == "function_call_output" and call_id in state.pending:
                name = state.pending.pop(call_id)
                try:
                    result = tool_result(item.get("output"))
                except ValueError as exc:
                    state.failure = str(exc)
                    break
                state.results.append({"tool": name, "result": result})

        if not state.failure and len(state.results) < len(state.requests):
            if state.pending:
                state.failure = "The Desktop did not deliver the requested tool result."
            else:
                name, args = state.requests[len(state.results)]
                call_id = "call_" + uuid.uuid4().hex
                state.pending[call_id] = name
                return {"id": "fc_"+uuid.uuid4().hex, "type":"function_call", "call_id":call_id,
                        "namespace":"mcp__cue", "name":name, "arguments":json.dumps(args), "status":"completed"}
        return {"id":"msg_"+uuid.uuid4().hex, "type":"message", "role":"assistant", "status":"completed",
                "content":[{"type":"output_text","text":"Cue verification finished.","annotations":[]}]}


def tool_approval(params, thread, turn, name, args, on_elicitation):
    """Relay only an empty, per-call Local approval form for the exact Cue request."""
    metadata = params.get("_meta", {})
    if not (thread and turn and name and params.get("threadId") == thread and params.get("turnId") == turn
            and params.get("environmentId") == "local" and params.get("serverName") == "cue"
            and params.get("mode") == "form" and params.get("requestedSchema") == {"type":"object", "properties":{}}
            and isinstance(metadata, dict) and metadata.get("codex_approval_kind") == "mcp_tool_call"
            and metadata.get("tool_name") == name and metadata.get("tool_params") == args):
        raise RuntimeError("Host requires another decision or a manual interaction")
    decision = on_elicitation(params)
    if decision == "accept":
        return {"action":"accept", "content":{}}
    if decision in ("decline", "cancel"):
        return {"action":decision}
    raise RuntimeError("No explicit decision for this Cue tool call")


def verified_calls(binary, root, arguments, profile=None, *, timeout=1000, ephemeral=False,
                   on_elicitation=None, trust_checkout=False):
    """Return {root, thread, calls:[{tool,result}]} from the Local model turn.

    The Desktop reports workspaces for a persistent chat, as in the Local UI.
    on_elicitation(params) can collect a person's decision for this one call.
    Return 'accept', 'decline' or 'cancel'. An accepted empty form is answered
    with {"action":"accept","content":{}}. No persistence metadata is sent.
    """
    root = Path(root).resolve(strict=True)
    if profile is not None:
        profile = Path(profile).resolve(strict=True)
    if not arguments or any(name not in ("info", "list", "consult", "models", "result", "await_result")
                            for name, _ in arguments):
        raise ValueError("This verifier supports info, list, models, consult, await_result and result.")
    if any(name == "consult" and args.get("scope") != "investigate" for name, args in arguments):
        raise ValueError("Acceptance consultations use investigate scope.")
    model = ThreadingHTTPServer(("127.0.0.1", 0), RequestedCalls)
    model.requests, model.results, model.pending = list(arguments), [], {}
    model.failure = None
    listener = threading.Thread(target=model.serve_forever, daemon=True)
    listener.start()
    # Limit the synthetic model to this child process. Keep the profile's auth,
    # marketplace, plugin approval policies and files as configured by the user.
    command = [str(binary)]
    options = {
        "model_provider":"cue-host-probe", "model":"local-test",
        "model_providers.cue-host-probe.name":"Loopback Cue test",
        "model_providers.cue-host-probe.wire_api":"responses",
        "model_providers.cue-host-probe.base_url":f"http://127.0.0.1:{model.server_port}/v1",
    }
    if trust_checkout:
        options["projects." + json.dumps(str(root)) + ".trust_level"] = "trusted"
    for key, value in options.items():
        command += ["-c", key+"="+json.dumps(value)]
    command += ["app-server", "--stdio"]
    proc = None
    try:
        proc = subprocess.Popen(command, cwd=root, env=desktop_env(profile, local_only=True),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf8")
        inbox = queue.Queue()
        def read():
            try:
                for line in proc.stdout:
                    inbox.put(json.loads(line))
            finally:
                inbox.put(None)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        def send(message):
            proc.stdin.write(json.dumps(message)+"\n")
            proc.stdin.flush()
        deadline = time.monotonic() + timeout
        thread = turn = None
        def receive():
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("The native verification turn timed out")
                try:
                    packet = inbox.get(timeout=remaining)
                except queue.Empty as exc:
                    raise TimeoutError("The native verification turn timed out") from exc
                if packet is None:
                    raise RuntimeError("Desktop app-server closed during the native verification turn")
                if "method" not in packet or "id" not in packet:
                    return packet
                if packet["method"] != "mcpServer/elicitation/request" or on_elicitation is None:
                    raise RuntimeError("Host requires a decision for " + packet["method"])
                index = len(model.results)
                if len(model.pending) != 1 or index >= len(arguments) or model.failure:
                    raise RuntimeError("The host request has no corresponding Cue call")
                name, args = arguments[index]
                if next(iter(model.pending.values())) != name:
                    raise RuntimeError("The pending Cue call changed")
                response = tool_approval(packet["params"], thread, turn, name, args, on_elicitation)
                if response["action"] != "accept":
                    model.failure = "The person declined or cancelled the Cue call."
                send({"id":packet["id"], "result":response})
        seq = 0
        def call(method, params):
            nonlocal seq
            seq += 1
            send({"id":seq, "method":method, "params":params})
            while True:
                packet = receive()
                if packet.get("id") == seq:
                    if "error" in packet:
                        raise RuntimeError(f"{method}: {packet['error']}")
                    return packet["result"]
        call("initialize",{"clientInfo":{"name":"cue-native-check","version":"1"},
                           "capabilities":{"experimentalApi":True}})
        send({"method":"initialized","params":{}})
        thread = call("thread/start",{"cwd":str(root), "ephemeral":ephemeral, "sandbox":"read-only",
            "modelProvider":"cue-host-probe", "model":"local-test","approvalPolicy":"on-request",
            "environments":[{"environmentId":"local","cwd":str(root)}]})["thread"]["id"]
        turn = call("turn/start", {"threadId":thread, "input":[{"type":"text",
            "text":"Run the requested read-only Cue verification in this project.", "text_elements":[]}]})["turn"]["id"]
        while True:
            packet = receive()
            if packet.get("method") != "turn/completed":
                continue
            params = packet["params"]
            if params["threadId"] == thread and params["turn"]["id"] == turn:
                if params["turn"]["status"] != "completed" or model.failure:
                    raise RuntimeError(str(model.failure or params["turn"].get("error")))
                break
        if [r["tool"] for r in model.results] != [name for name, _ in arguments]:
            raise RuntimeError("The native turn completed without all requested tool calls")
        return {"root":str(root), "thread":thread, "calls":model.results}
    finally:
        if proc is not None:
            proc.stdin.close()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=5)
            proc.stdout.close()
        model.shutdown()
        model.server_close()
        listener.join(timeout=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--consult-json", help="JSON object with investigate consultation arguments")
    args = parser.parse_args()
    requests = [("info", {})]
    if args.consult_json:
        requests.append(("consult", json.loads(args.consult_json)))
    else:
        requests.append(("list", {}))
    print(json.dumps(verified_calls(args.codex, args.root, requests, args.profile), ensure_ascii=False, indent=2))
