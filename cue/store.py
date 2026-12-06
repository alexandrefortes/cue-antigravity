import json
import sqlite3
import uuid
from contextlib import contextmanager
from .workspace import clean_text

ACTIVE = ("running", "waiting", "cancelling")
TERMINAL = ("completed", "partial", "failed", "cancelled", "uncertain")


def uid():
    return uuid.uuid4().hex


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalized(request, inherited="project"):
    return {**request, "adapter": request.get("adapter", "cue-antigravity"),
            "access": request.get("access", inherited),
            "test_network": request.get("test_network", False),
            "required_evidence": sorted(request.get("required_evidence", [])),
            "references": sorted(request.get("references", []))}


class Store:
    def __init__(self, database, project, limit=4):
        if not 1 <= limit <= 32:
            raise ValueError("Limite inválido")
        self.limit = limit
        self.project = project
        self.on_attention = None
        self.db = sqlite3.connect(database, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
          PRAGMA journal_mode=WAL;
          PRAGMA synchronous=FULL;
          PRAGMA foreign_keys=ON;
          CREATE TABLE IF NOT EXISTS binding(project TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS tasks(
            id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, request TEXT NOT NULL, state TEXT NOT NULL,
            session TEXT, parent TEXT, result TEXT, cleanup TEXT NOT NULL DEFAULT 'none');
          CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, task TEXT NOT NULL, detail TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS task_events ON events(task,seq);
          CREATE TABLE IF NOT EXISTS proposals(
            id TEXT PRIMARY KEY, task TEXT UNIQUE NOT NULL, state TEXT NOT NULL, delta TEXT NOT NULL,
            indices TEXT NOT NULL, base TEXT NOT NULL, journal TEXT);
          CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, task TEXT NOT NULL, body TEXT NOT NULL,
                                                state TEXT NOT NULL DEFAULT 'pending');
        """
        )
        try:
            with self.tx():
                bound = self.db.execute("SELECT project FROM binding").fetchone()
                if bound and bound[0] != project:
                    raise ValueError("Volume pertence a outro projeto")
                self.db.execute("INSERT OR IGNORE INTO binding VALUES (?)", (project,))
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def event(self, task, detail):
        self.db.execute("INSERT INTO events(task,detail) VALUES (?,?)", (task, dump(detail)))
        if self.on_attention and detail.get("state") in (*TERMINAL, "waiting"):
            self.on_attention(task)

    def row(self, task):
        row = self.db.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
        if not row:
            raise ValueError("Tarefa desconhecida neste projeto")
        return row

    def status(self, task):
        row = self.row(task)
        approval = self.db.execute(
            "SELECT body FROM approvals WHERE task=? AND state='pending'", (task,)
        ).fetchone()
        prop = self.db.execute("SELECT id,state FROM proposals WHERE task=?", (task,)).fetchone()
        last = self.db.execute(
            "SELECT seq,detail FROM events WHERE task=? ORDER BY seq DESC LIMIT 1", (task,)
        ).fetchone()
        return {
            "task": task,
            "adapter": "cue-antigravity",
            "state": row["state"],
            "session": row["session"],
            "cleanup": row["cleanup"],
            "approval": json.loads(approval[0]) if approval else None,
            "proposal": dict(prop) if prop else None,
            "cursor": last[0],
            "last": json.loads(last[1]),
        }

    def submit(self, request):
        key = request["key"]
        if (
            request["scope"] not in ("investigate", "propose", "fix")
            or request.get("adapter", "cue-antigravity") != "cue-antigravity"
        ):
            raise ValueError("Escopo ou adaptador inválido")
        for n in ("key", "goal", "expected"):
            if (
                not isinstance(request[n], str)
                or not request[n].strip()
                or len(request[n]) > (200 if n == "key" else 8000)
            ):
                raise ValueError("Campo inválido: " + n)
        for name in ("model", "effort"):
            if name in request and (not isinstance(request[name], str) or
                                    not 0 < len(request[name].strip()) <= 160):
                raise ValueError("Opção inválida: " + name)
        evidence = request.get("required_evidence", [])
        if (not isinstance(evidence, list) or len(evidence) > 2
                or any(item not in ("git", "test") for item in evidence)
                or len(set(evidence)) != len(evidence)):
            raise ValueError("required_evidence deve conter git, test, ambos ou nenhum")
        if "test_network" in request and (
            type(request["test_network"]) is not bool or "test" not in evidence
        ):
            raise ValueError("test_network exige um teste cadastrado solicitado em required_evidence")
        refs = request.get("references", [])
        if (not isinstance(refs, list) or len(refs) > 64 or
                any(not isinstance(ref, str) or not 0 < len(ref) <= 1024 for ref in refs)):
            raise ValueError("Referências de arquivo inválidas")
        if clean_text(dump(request)) != dump(request):
            raise ValueError("Remova credenciais da solicitação")
        with self.tx():
            parent = request.get("previous")
            session = None
            inherited = "project"
            if parent:
                source = self.row(parent)
                prior = json.loads(source["request"])
                resumable = source["state"] in ("partial", "uncertain") and prior["scope"] == "investigate"
                if (source["state"] != "completed" and not resumable) or not source["session"]:
                    raise ValueError("Continuação exige tarefa concluída ou investigação retomável neste projeto")
                if resumable and request["scope"] != "investigate":
                    raise ValueError("Uma retomada parcial deve preservar o escopo de investigação")
                session = source["session"]
                inherited = prior.get("access", "project")
            effective = normalized(request, inherited)
            mode = effective["access"]
            if mode not in ("project", "text_only"):
                raise ValueError("Modalidade de acesso inválida")
            if parent and inherited != mode:
                raise ValueError("Uma mudança de modalidade exige nova sessão")
            if mode == "text_only" and (evidence or request["scope"] != "investigate"):
                raise ValueError("text_only requer investigate e não admite evidência de projeto")
            old = self.db.execute("SELECT id,request FROM tasks WHERE key=?", (key,)).fetchone()
            if old:
                if normalized(json.loads(old[1]), inherited) != effective:
                    raise ValueError("Chave já utilizada para outro pedido")
                return self.status(old[0])
            # Inheritance is durable even through multi-generation continuations. Existing
            # v0.2.3 requests keep their bytes and compare with the same semantic defaults.
            if mode == "text_only":
                request = {**request, "access": mode}
            task = uid()
            self.db.execute(
                "INSERT INTO tasks(id,key,request,state,parent,session) VALUES (?,?,?,'queued',?,?)",
                (task, key, dump(request), parent, session),
            )
            self.event(task, {"state": "queued"})
        return self.status(task)

    def claim(self):
        with self.tx():
            live = self.db.execute(
                "SELECT session FROM tasks WHERE state IN ('running','waiting','cancelling')"
            ).fetchall()
            if len(live) >= self.limit:
                return None
            busy = {r[0] for r in live if r[0]}
            for row in self.db.execute("SELECT * FROM tasks WHERE state='queued' ORDER BY rowid"):
                if row["session"] not in busy:
                    self.db.execute(
                        "UPDATE tasks SET state='running',cleanup='pending' WHERE id=?", (row["id"],)
                    )
                    self.event(row["id"], {"state": "running"})
                    return row["id"]
        return None

    def cancel(self, task):
        with self.tx():
            state = self.row(task)["state"]
            if state not in TERMINAL and state != "cancelling":
                state = "cancelled" if state == "queued" else "cancelling"
                self.db.execute("UPDATE tasks SET state=? WHERE id=?", (state, task))
                self.db.execute(
                    "UPDATE approvals SET state='expired' WHERE task=? AND state='pending'", (task,)
                )
                self.event(task, {"state": state})
        return self.status(task)

    def finish(self, task, state, result, patch=None):
        with self.tx():
            old = self.row(task)["state"]
            if old in TERMINAL:
                return
            if old == "cancelling":
                state, patch = "cancelled", None
                result = {**result, "reason": "cancelled", "diagnosis": "Turno cancelado"}
            if patch and state == "completed":
                pid = uid()
                self.db.execute(
                    "INSERT INTO proposals VALUES (?,?,'pending',?,?,?,NULL)",
                    (pid, task, dump(patch["delta"]), dump(patch["index"]), patch["base"]),
                )
                result["proposal"] = pid
            self.db.execute(
                "UPDATE approvals SET state='expired' WHERE task=? AND state='pending'", (task,)
            )
            self.db.execute("UPDATE tasks SET state=?,result=? WHERE id=?", (state, dump(result), task))
            self.event(task, {"state": state})

    def recover(self):
        for row in self.db.execute(
            "SELECT id,state FROM tasks WHERE state IN ('running','waiting','cancelling')"
        ).fetchall():
            evidence = json.loads(self.row(row[0])["result"] or "{}")
            self.finish(
                row[0],
                "uncertain",
                {
                    **evidence,
                    "reason": "service_interrupted",
                    "diagnosis": "Serviço interrompido durante o turno. Efeitos incertos; sem repetição automática.",
                },
            )
        self.db.execute("UPDATE proposals SET state='interrupted' WHERE state='applying'")

    def permission(self, task, operation):
        with self.tx():
            row = self.row(task)
            if row["state"] != "running":
                raise ValueError("Turno inativo")
            aid = uid()
            body = {
                "id": aid,
                "project": self.project,
                "task": task,
                "session": row["session"],
                "operation": operation,
            }
            self.db.execute(
                "INSERT INTO approvals(id,task,body) VALUES (?,?,?)", (aid, task, dump(body))
            )
            self.db.execute("UPDATE tasks SET state='waiting' WHERE id=?", (task,))
            self.event(task, {"state": "waiting", "approval": aid})
            return body

    def decide(self, aid, decision, signature, verify):
        with self.tx():
            row = self.db.execute(
                "SELECT * FROM approvals WHERE id=? AND state='pending'", (aid,)
            ).fetchone()
            if (
                not row
                or decision not in ("allow", "deny")
                or self.row(row["task"])["state"] != "waiting"
            ):
                raise ValueError("Decisão inválida ou expirada")
            verify(dump({"request": json.loads(row["body"]), "decision": decision}).encode(), signature)
            self.db.execute("UPDATE approvals SET state=? WHERE id=?", (decision, aid))
            self.db.execute("UPDATE tasks SET state='running' WHERE id=?", (row["task"],))
            self.event(row["task"], {"decision": decision, "approval": aid})
            return {"decision": decision}

    def expire_permission(self, task, aid):
        with self.tx():
            result = self.db.execute(
                "UPDATE approvals SET state='expired' WHERE id=? AND task=? AND state='pending'", (aid, task)
            )
            if result.rowcount:
                self.db.execute("UPDATE tasks SET state='running' WHERE id=? AND state='waiting'", (task,))
                self.event(task, {"decision": "expired", "approval": aid})

    def proposal(self, task, pid):
        p = self.db.execute("SELECT * FROM proposals WHERE task=? AND id=?", (task, pid)).fetchone()
        if not p:
            raise ValueError("Proposta desconhecida")
        return p
