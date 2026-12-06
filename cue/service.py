"""Long-running scheduler and project-bound RPC on a private Unix socket."""
import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path
from . import __version__
from .controller import Controller
from .patches import patch_action
from .store import Store, TERMINAL, dump
from .worker import Worker, verify_signature
from .workspace import clean_text

SOCKET = "/tmp/cue.sock"
ATTENTION_TIMEOUT = 900
COMPACT_REPORT = 6000
REPORT_PAGE = 16000
EVENT_PAGE = 100
DELEGATION = ({"key", "goal", "scope", "expected"}, {
    "adapter", "previous", "model", "effort", "access", "required_evidence", "references", "test_network",
})
FIELDS = {
    "delegate": DELEGATION,
    "consult": DELEGATION,
    "await_result": ({"task"}, set()),
    "models": (set(), set()),
    "info": (set(), set()),
    "list": (set(), {"state"}),
    "status": ({"task"}, set()),
    "wait": ({"task"}, {"cursor", "seconds"}),
    "result": ({"task"}, {"report_offset", "report_limit"}),
    "cancel": ({"task"}, set()),
    "decision": ({"id", "decision", "signature"}, set()),
    "patch": ({"task", "id", "action"}, {"full"}),
}


class Service:
    def __init__(self, store, root, ctrl, adapter=None):
        self.s, self.root, self.ctrl = store, root, ctrl
        self.worker = Worker(store, root, ctrl, *([adapter] if adapter else []))
        self.jobs = {}
        self.listeners = {}
        self.s.on_attention = self.wake

    def wake(self, task):
        for listener in self.listeners.get(task, ()):
            listener.set()

    async def await_result(self, task):
        # Register before checking SQLite. Wakeups only schedule the reader, which sees
        # committed state when control returns to the event loop.
        event = asyncio.Event()
        listeners = self.listeners.setdefault(task, set())
        listeners.add(event)
        try:
            async with asyncio.timeout(ATTENTION_TIMEOUT):
                while True:
                    event.clear()
                    row = self.s.row(task)
                    state = row["state"]
                    if state == "waiting":
                        return {"task": task, "state": state, "approval": self.s.status(task)["approval"]}
                    if state in TERMINAL:
                        data = json.loads(row["result"] or "{}")
                        report = data.get("report") or data.get("diagnosis") or ""
                        reply = {"task": task, "state": state, "report": report[:COMPACT_REPORT]}
                        request = json.loads(row["request"])
                        tests = data.get("tests")
                        opened = data.get("opened")
                        evidence = data.get("evidence")
                        if opened is None and evidence is not None:
                            opened = set(evidence) - {"git"}
                        selection = data.get("selection") or {}
                        git_used = "git" in data if evidence is not None or "git" in data else None
                        if "access" not in data and not git_used and evidence and "git" in evidence:
                            # v0.2.3 shared a namespace between evidence paths and the Git marker.
                            git_used = bool(self.s.db.execute(
                                "SELECT 1 FROM events WHERE task=? AND detail=? LIMIT 1",
                                (task, dump({"action": "git"})),
                            ).fetchone())
                            if not git_used:
                                opened.add("git")
                        if "git_used" in data:
                            git_used = data["git_used"]
                        reply.update(
                            access=request.get("access", "project"),
                            selection={k: selection.get(k) for k in ("model", "effort")},
                            files_opened=len(opened) if opened is not None else None,
                            git_used=git_used,
                            tests_run=len(tests) if tests is not None else None,
                            test_exit_codes=[run.get("exit") for run in tests] if tests is not None else None,
                            truncated=True if len(report) > COMPACT_REPORT else data.get("truncated"),
                        )
                        for key in ("reason", "diagnosis", "missing_evidence", "stop_reason", "git_operations",
                                    "context_usage"):
                            if key in data:
                                reply[key] = data[key]
                        if "proposal" in data:
                            reply["proposal"] = data["proposal"]
                        return reply
                    await event.wait()
        except TimeoutError:
            return {"task": task, "state": self.s.row(task)["state"], "resume": "await_result"}
        finally:
            listeners.discard(event)
            if not listeners:
                del self.listeners[task]

    async def dispatch(self, name, args):
        if name not in FIELDS or not isinstance(args, dict):
            raise ValueError("Operação inválida")
        required, optional = FIELDS[name]
        if required - args.keys() or args.keys() - required - optional:
            raise ValueError("Argumentos fora do contrato")
        if name == "models":
            return await asyncio.to_thread(self.ctrl.models)
        if name == "info":
            return {"project": self.s.project, "root": self.ctrl.cfg.get("root") or self.ctrl.cfg["target"]["source"],
                    "service_version": __version__}
        if name in ("delegate", "consult"):
            if name == "consult":
                receipt = self.s.submit({**args, "compact": True})
                return await self.await_result(receipt["task"])
            return self.s.submit(args)
        if name == "list":
            rows = self.s.db.execute(
                "SELECT id FROM tasks WHERE (? IS NULL OR state=?) ORDER BY rowid DESC",
                (args.get("state"), args.get("state")),
            )
            return [self.s.status(r[0]) for r in rows]
        if name == "decision":
            return self.s.decide(
                args["id"],
                args["decision"],
                args["signature"],
                lambda m, s: verify_signature(self.ctrl.cfg.get("signer"), m, s),
            )
        task = args["task"]
        if name == "await_result":
            return await self.await_result(task)
        if name == "status":
            return self.s.status(task)
        if name == "result":
            row = self.s.row(task)
            data = json.loads(row["result"] or "null")
            offset = args.get("report_offset", 0)
            limit = args.get("report_limit", REPORT_PAGE)
            if type(offset) != int or offset < 0 or type(limit) != int or not 1 <= limit <= 64000:
                raise ValueError("Paginação de parecer inválida")
            if data and "report" in data:
                report = data["report"]
                end = offset + limit
                data["report"] = report[offset:end]
                data["report_next_offset"] = end if len(report) > end else None
                data["report_total_chars"] = len(report)
            return {"task": task, "state": row["state"], "result": data}
        if name == "cancel":
            return self.s.cancel(task)
        if name == "patch":
            full = args.get("full", False)
            if type(full) != bool or ("full" in args and args["action"] != "inspect"):
                raise ValueError("full é uma opção booleana de inspect")
            if args["action"] in ("apply", "resume"):
                if self.ctrl.cfg.get("personal") is True:
                    self.ctrl.verify_binding()
                else:
                    self.ctrl.target()
            return patch_action(
                self.s, self.root, task, args["id"], args["action"],
                self.ctrl.cfg.get("excluded_paths", ()), full=full,
            )
        cursor, seconds = args.get("cursor", 0), args.get("seconds", 2)
        if type(cursor) != int or cursor < 0 or type(seconds) != int or not 0 <= seconds <= 15:
            raise ValueError("Cursor ou duração de espera inválida")
        end = time.monotonic() + seconds
        while True:
            status = self.s.status(task)
            if status["cursor"] > cursor or status["state"] in TERMINAL or time.monotonic() >= end:
                events = self.s.db.execute(
                    "SELECT seq,detail FROM events WHERE task=? AND seq>? ORDER BY seq LIMIT ?",
                    (task, cursor, EVENT_PAGE + 1)
                ).fetchall()
                shown = [{"cursor": r[0], **json.loads(r[1])} for r in events[:EVENT_PAGE]]
                return {**status, "events": shown,
                        "next_cursor": shown[-1]["cursor"] if len(events) > EVENT_PAGE else None}
            await asyncio.sleep(0.1)

    async def tick(self):
        for tid, job in list(self.jobs.items()):
            if job.done():
                self.jobs.pop(tid)
                if job.cancelled():
                    self.s.finish(tid, "cancelled", {"report": "Turno cancelado"})
                else:
                    try:
                        job.result()
                    except Exception:
                        self.s.event(tid, {"cleanup": "adapter disconnected"})
            elif self.s.row(tid)["state"] == "cancelling":
                job.cancel()
        pending = self.s.db.execute(
            "SELECT id FROM tasks WHERE cleanup='pending' AND state IN ('completed','partial','failed','cancelled','uncertain')"
        ).fetchall()
        for row in pending:
            tid = row[0]
            if tid in self.jobs:
                continue
            try:
                await asyncio.to_thread(self.ctrl.cleanup, tid)
                self.s.db.execute("UPDATE tasks SET cleanup='clean' WHERE id=?", (tid,))
                self.s.event(tid, {"cleanup": "clean"})
            except (OSError, ValueError, TimeoutError):
                continue
        while len(self.jobs) < self.s.limit and (tid := self.s.claim()):
            self.jobs[tid] = asyncio.create_task(self.worker.run(tid))

    async def handle(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            data = json.loads(line)
            if data.get("project") != self.s.project:
                raise ValueError("Vínculo de projeto inválido")
            result = {"ok": await self.dispatch(data["tool"], data["args"])}
        except Exception as exc:
            result = {"error": clean_text(str(exc))[:1500]}
        try:
            writer.write((dump(result) + "\n").encode())
            await writer.drain()
        finally:
            writer.close()


async def serve(cfg):
    import fcntl

    controller = Controller(cfg)
    controller.verify_binding()
    # Enforce one reconciliation owner even if a second service mounts the same volume.
    with open("/state/service.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store = Store("/state/tasks.sqlite", cfg["project"], cfg["slots"])
        store.recover()
        service = Service(store, Path("/workspace"), controller)
        Path(SOCKET).unlink(missing_ok=True)
        async with await asyncio.start_unix_server(service.handle, SOCKET, limit=1024 * 1024):
            os.chmod(SOCKET, 0o600)
            while True:
                await service.tick()
                await asyncio.sleep(0.2)


def rpc():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(25)
        sock.connect(SOCKET)
        data = sys.stdin.buffer.readline(1024 * 1024)
        name = json.loads(data).get("tool")
        if name in ("consult", "await_result"):
            sock.settimeout(ATTENTION_TIMEOUT + 30)
        elif name == "models":
            sock.settimeout(40)
        sock.sendall(data.rstrip(b"\n") + b"\n")
        with sock.makefile("rb") as reply:
            sys.stdout.buffer.write(reply.readline())


if __name__ == "__main__":
    if sys.argv[1:] == ["rpc"]:
        rpc()
    else:
        asyncio.run(serve(json.loads(os.environ["CUE_CONFIG"])))
