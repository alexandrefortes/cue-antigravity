"""Deterministic Responses fixture for the Codex side of an end-to-end desktop-host turn."""
import json
import uuid
from http.server import BaseHTTPRequestHandler


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return
        if isinstance(parsed, (list, dict)):
            yield from objects(parsed)


class LocalTurn(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def step(self, body):
        state = self.server

        def tool(name, args, namespace="mcp__cue"):
            cid = "call_" + uuid.uuid4().hex
            state.calls[cid] = name
            item = {
                "id": "fc_" + uuid.uuid4().hex,
                "type": "function_call",
                "call_id": cid,
                "name": name,
                "arguments": json.dumps(args),
                "status": "completed",
            }
            if namespace:
                item["namespace"] = namespace
            return item

        def say(text):
            return {
                "id": "msg_" + uuid.uuid4().hex,
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }

        if not state.investigate:
            return say("Perfil de teste pronto.")
        last = next(
            (row for row in reversed(body["input"]) if row.get("type") == "function_call_output"), None
        )
        if last is None:
            return tool(
                "consult" if getattr(state, "compact", False) else "delegate",
                {
                    "key": state.key,
                    "goal": "Investigue a falha do teste local.",
                    "scope": "investigate",
                    "required_evidence": ["git", "test"],
                    "expected": "Parecer com arquivo, linha e resultado do teste.",
                },
            )
        source = state.calls[last["call_id"]]
        payload = last["output"]
        if source == "exec_command":
            if "return 17" not in str(payload):
                raise ValueError(
                    "O Git do Codex não confirmou a alteração local: " + str(payload)[:400]
                )
            return tool("wait", {"task": state.task, "cursor": 0, "seconds": 2})
        receipt = next((o for o in objects(payload) if "task" in o and "state" in o), None)
        if not receipt:
            raise ValueError("Ferramenta sem recibo de tarefa: " + str(payload)[:500])
        if source == "consult":
            assert receipt["state"] == "completed" and "target.py:2" in receipt["report"]
            assert not {"tests", "git", "events", "evidence", "result"} & receipt.keys()
            state.report = receipt["report"]
            return say(state.report)
        if source == "delegate":
            state.task = receipt["task"]
            return tool(
                "exec_command",
                {
                    "cmd": "git diff --no-ext-diff -- target.py",
                    "workdir": str(state.project),
                    "max_output_tokens": 400,
                },
                None,
            )
        if receipt["task"] != state.task:
            raise ValueError("Resultado de outra tarefa")
        if source == "wait":
            if receipt["state"] in ("completed", "failed", "uncertain", "cancelled"):
                return tool("result", {"task": state.task})
            return tool("wait", {"task": state.task, "cursor": receipt["cursor"], "seconds": 2})
        if source != "result" or receipt["state"] != "completed":
            raise ValueError("Investigação interrompida: " + str(receipt)[:600])
        evidence = receipt["result"]
        if "got 17" not in evidence["tests"][0]["output"] or "target.py:2" not in evidence["report"]:
            raise ValueError("Parecer sem evidência")
        state.report = evidence["report"]
        return say(state.report)

    def do_POST(self):
        try:
            payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            item = self.step(json.loads(payload))
        except Exception as exc:
            self.server.failure = str(exc)
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        response = {
            "id": "resp_" + uuid.uuid4().hex,
            "object": "response",
            "status": "in_progress",
            "output": [],
        }
        events = [
            {"type": "response.created", "response": response},
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {**item, "status": "in_progress"},
            },
        ]
        if item["type"] == "message":
            events.append(
                {
                    "type": "response.output_text.delta",
                    "item_id": item["id"],
                    "output_index": 0,
                    "content_index": 0,
                    "delta": item["content"][0]["text"],
                }
            )
        events.extend(
            [
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {
                    "type": "response.completed",
                    "response": {**response, "status": "completed", "output": [item]},
                },
            ]
        )
        for i, event in enumerate(events):
            self.wfile.write(("data: " + json.dumps({**event, "sequence_number": i}) + "\n\n").encode())
