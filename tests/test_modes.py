"""Exercise the service over real bidirectional ACP pipes with a disposable account and project."""
import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch


def acp_peer(profile, task):
    commands = iter(json.loads((profile / "commands.json").read_text()))
    transcript = (profile / (task + ".jsonl")).open("w", encoding="utf8")
    sid = None

    def record(direction, message):
        print(json.dumps([direction, message]), file=transcript, flush=True)

    def send(**message):
        message = {"jsonrpc": "2.0", **message}
        record("out", message)
        print(json.dumps(message), flush=True)

    def update(text):
        send(method="session/update", params={"sessionId": sid, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}})

    for line in sys.stdin:
        packet = json.loads(line)
        record("in", packet)
        method = packet["method"]
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        elif method in ("session/new", "session/load"):
            sid = packet["params"].get("sessionId") or uuid.uuid4().hex
            history = profile / (sid + ".history")
            if method == "session/load":
                for item in history.read_text(encoding="utf8").splitlines():
                    update(json.loads(item))
            options = [{"category": key, "type": "select", "currentValue": value}
                       for key, value in (("model", "fixture"), ("thought_level", "high"))]
            result = {"sessionId": sid, "configOptions": options}
        elif method == "session/prompt":
            prompt = packet["params"]["prompt"][0]["text"]
            with history.open("a", encoding="utf8") as out:
                print(json.dumps(prompt), file=out)
            command = next(commands)
            update(command if isinstance(command, str) else json.dumps(command))
            result = {"stopReason": "end_turn"}
        elif method == "session/cancel":
            break
        else:
            raise ValueError(method)
        send(id=packet["id"], result=result)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--acp-peer":
    acp_peer(Path(sys.argv[2]), sys.argv[3])
    sys.exit()


from cue.service import Service
from cue.controller import Controller, TestPreparationError, check_account_policy
from cue.store import Store, dump


class FixtureController:
    def __init__(self, profile):
        self.profile = profile
        self.cfg = {"test": [sys.executable, "-B", "check.py"]}
        self.running = True
        self.target_calls = 0
        self.copies = []

    def target(self):
        self.target_calls += 1
        if not self.running:
            raise AssertionError("Development target is stopped")

    async def provider(self, task):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-u", __file__, "--acp-peer", str(self.profile), task,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1024 * 1024,
        )

    async def test(self, task, files, network):
        self.copies.append(files)
        self.target()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, (_, data) in files.items():
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(base64.b64decode(data))
            run = subprocess.run(self.cfg["test"], cwd=root, capture_output=True, check=False)
            return {"exit": run.returncode, "output": run.stdout.decode(), "argv": self.cfg["test"]}


class AccessModes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name)
        self.root = self.profile / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.git_marker = "GIT_" + uuid.uuid4().hex
        self.test_marker = "RUN_" + uuid.uuid4().hex
        self.source = self.root / "target.py"
        self.source.write_text("v = 0\n")
        subprocess.run(["git", "add", "target.py"], cwd=self.root, check=True)
        self.source.write_text("v = 1 # " + self.git_marker + "\n")
        (self.root / "check.py").write_text(
            f'print("RUN_" + "{self.test_marker[4:]}")\nraise SystemExit(9)\n'
        )
        self.store = Store(":memory:", "fixture")
        self.addCleanup(self.store.db.close)
        self.ctrl = FixtureController(self.profile)
        self.service = Service(self.store, self.root, self.ctrl)

    def request(self, **extra):
        return {"key": uuid.uuid4().hex, "goal": "Review the example", "expected": "Short answer",
                "scope": "investigate", **extra}

    async def consult(self, commands, **extra):
        (self.profile / "commands.json").write_text(dump(commands), encoding="utf8")
        pending = asyncio.create_task(self.service.dispatch("consult", self.request(**extra)))
        await asyncio.sleep(0)
        task = self.store.claim()
        self.assertTrue(task)
        await asyncio.wait_for(self.service.worker.run(task), 25)
        return await asyncio.wait_for(pending, 1)

    def final(self, report="OK"):
        return {"action": "final", "report": report}

    def transcript(self, task):
        return (self.profile / (task + ".jsonl")).read_text(encoding="utf8")

    def action_results(self, task):
        results = []
        for record in self.transcript(task).splitlines():
            direction, message = json.loads(record)
            if direction == "in" and message.get("method") == "session/prompt":
                text = message["params"]["prompt"][0]["text"]
                if text.startswith("{"):
                    results.append(json.loads(text)["result"])
        return results

    async def test_acp_opens_distributed_skill_only_after_reading_concrete_reference(self):
        reference = ".agents/playbooks/review.md"
        skill = "plugins/cue-antigravity/skills/investigar/SKILL.md"
        marker = "DISTRIBUTION_" + uuid.uuid4().hex
        for name, content in ((reference, "See " + skill), (skill, marker)):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        receipt = await self.consult([{"action": "list"}, {"action": "read", "path": skill},
                                      {"action": "read", "path": reference}, {"action": "read", "path": skill},
                                      {"action": "git"}, {"action": "test"}, self.final()])
        self.assertEqual("completed", receipt["state"], receipt)
        listing, denied, source, opened, git, _ = self.action_results(receipt["task"])
        self.assertIn(reference, listing["paths"])
        self.assertNotIn(skill, listing["paths"])
        self.assertIn("denied", denied)
        self.assertIn(skill, source["text"])
        self.assertIn(marker, opened["text"])
        self.assertNotIn(skill, dump(git))
        self.assertNotIn(marker, dump(git))
        self.assertNotIn(skill, self.ctrl.copies[0])
        self.assertEqual(2, receipt["files_opened"])

    async def test_project_path_denials_explain_the_rule_on_acp_and_in_events(self):
        config = ".codex/config.toml"
        marketplace = ".agents/plugins/marketplace.json"
        excluded = ".agents/internal/report.md"
        sensitive = ".codex/notes.md"
        credentials = ".codex/auth.json"
        binding = "plugins/cue-antigravity/binding.json"
        bridge = "plugins/cue-antigravity/bridge.mts"
        self.ctrl.cfg["excluded_paths"] = [excluded]
        private_marker = "BLOCKED_FILE_CONTENT_" + uuid.uuid4().hex
        invalid = "../OUTSIDE_" + uuid.uuid4().hex
        for name in (config, marketplace, excluded, sensitive, credentials, binding, bridge):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(private_marker if name != sensitive else private_marker + " ghp_" + "x" * 32)
        write_marker = "PROPOSED_TEXT_" + uuid.uuid4().hex
        commands = [{"action": "write", "path": config, "text": write_marker},
                    {"action": "delete", "path": marketplace},
                    {"action": "read", "path": excluded},
                    {"action": "read", "path": sensitive},
                    {"action": "read", "path": credentials},
                    {"action": "read", "path": binding},
                    {"action": "read", "path": bridge}]
        invalid_read = {"action": "read", "path": invalid}
        receipt = await self.consult([*commands, invalid_read, self.final()], scope="propose", references=[binding])
        self.assertEqual("completed", receipt["state"], receipt)
        self.assertEqual(0, receipt["files_opened"])
        self.assertNotIn("proposal", receipt)
        wire_results = self.action_results(receipt["task"])
        events = [json.loads(row[0]) for row in self.store.db.execute(
            "SELECT detail FROM events WHERE task=? ORDER BY seq", (receipt["task"],))]
        denials = [event for event in events if "denied" in event]
        self.assertEqual(len(commands) + 1, len(wire_results))
        self.assertEqual(len(commands) + 1, len(denials))
        rules = ("somente leitura", "somente leitura", "exclusão", "sensível",
                 "credenciais", "binding", "referência")
        for cmd, result, event, rule in zip(commands, wire_results, denials, rules):
            with self.subTest(action=cmd["action"], path=cmd["path"]):
                self.assertEqual(cmd["path"], event["path"])
                self.assertIn(cmd["path"], json.dumps(result))
                self.assertIn(rule, result["denied"].lower())
                self.assertEqual(result["denied"], event["denied"])
        self.assertIn("relativo inválido", wire_results[-1]["denied"])
        for record in wire_results, events, receipt:
            serialized = json.dumps(record)
            self.assertNotIn(private_marker, serialized)
            self.assertNotIn(write_marker, serialized)
            self.assertNotIn(invalid, serialized)
            self.assertNotIn(self.root.as_posix(), serialized.replace("\\\\", "/"))

    async def test_acp_textual_session_and_reply_deny_every_project_action(self):
        project = await self.consult(
            [self.final(), {"action": "git"}, self.final(), {"action": "test"}, self.final()],
            required_evidence=["git", "test"],
        )
        self.assertEqual("completed", project["state"], project)
        self.assertEqual("project", project["access"])
        self.assertTrue(project["git_used"])
        self.assertEqual([9], project["test_exit_codes"])
        self.assertEqual(1, project["tests_run"])
        wire = self.transcript(project["task"])
        self.assertIn(self.git_marker, wire)
        self.assertIn(self.test_marker, wire)
        self.assertIn("required_actions", wire)
        self.assertNotIn(self.git_marker, dump(project))
        self.assertNotIn(self.test_marker, dump(project))

        self.ctrl.running = False
        calls = self.ctrl.target_calls
        commands = [{"action": action, "path": "target.py"} for action in
                    ("list", "git", "test", "read", "write", "delete")]
        with patch("cue.worker.ProjectTurn", side_effect=AssertionError("workspace accessed")):
            first = await self.consult([*commands, self.final()], access="text_only")
            second = await self.consult([*commands, self.final()], previous=first["task"])
        self.assertEqual(self.ctrl.target_calls, calls)
        for receipt in first, second:
            self.assertEqual(receipt["state"], "completed", receipt)
            self.assertEqual("text_only", receipt["access"])
            self.assertEqual(0, receipt["files_opened"])
            self.assertIs(False, receipt["git_used"])
            self.assertEqual([], receipt["test_exit_codes"])
            self.assertEqual(0, receipt["tests_run"])
            self.assertEqual({"model": "fixture", "effort": "high"}, receipt["selection"])
            wire = self.transcript(receipt["task"])
            self.assertNotIn(self.git_marker, wire)
            self.assertNotIn(self.test_marker, wire)
            self.assertIn("denied", wire)
        self.assertIn("session/load", self.transcript(second["task"]))
        for args in ({"access": "text_only", "required_evidence": ["git"]},
                     {"previous": first["task"], "access": "project"},
                     {"previous": project["task"], "access": "text_only"}):
            with self.assertRaises(ValueError):
                await self.service.dispatch("delegate", self.request(**args))
        self.assertEqual(self.ctrl.target_calls, calls)

    async def test_read_only_pagination_and_lineage_do_not_materialize(self):
        with patch("cue.worker.ProjectView.materialize", side_effect=AssertionError("capture")), \
             patch("cue.worker.ProjectView.git", side_effect=AssertionError("diff")):
            commands = ["malformed action", {"action": "read", "path": "target.py"},
                        {"action": "read", "path": "target.py", "line": 1, "column": 2},
                        self.final()]
            first = await self.consult(commands)
            self.assertEqual("completed", first["state"], first)
            self.assertEqual(1, first["files_opened"])
            self.assertFalse(first["git_used"])
            self.assertEqual(0, first["tests_run"])
            (self.root / "unread").write_text("independent change")
            second = await self.consult([self.final()], previous=first["task"])
            self.assertEqual("completed", second["state"])
            self.source.write_text("changed again")
            stale = await self.consult([self.final()], previous=second["task"])
            self.assertEqual("failed", stale["state"])
            self.assertFalse((self.profile / (stale["task"] + ".jsonl")).exists())

    async def test_final_version_of_changes_needs_test_and_base_survives_reply(self):
        commands = [{"action": "write", "path": "target.py", "text": "v = 2"},
                    {"action": "test"},
                    {"action": "write", "path": "target.py", "text": "v = 3"},
                    self.final(), {"action": "test"}, self.final()]
        edited = await self.consult(commands, scope="propose")
        self.assertEqual("completed", edited["state"], edited)
        self.assertIn("proposal", edited)
        self.assertIn("required_actions", self.transcript(edited["task"]))
        self.assertEqual([9, 9], edited["test_exit_codes"])
        self.assertEqual(b"v = 3", base64.b64decode(self.ctrl.copies[-1]["target.py"][1]))
        self.assertIn(self.git_marker, self.source.read_text())
        follow = await self.consult([{"action": "read", "path": "target.py"}, self.final()],
                                    previous=edited["task"])
        self.assertEqual("completed", follow["state"], follow)
        self.assertIn("v = 3", self.transcript(follow["task"]))
        self.source.write_text("concurrent work\n")
        stale = await self.consult([self.final()], previous=follow["task"])
        self.assertEqual("failed", stale["state"])

    async def test_old_key_replay_with_explicit_defaults_preserves_request_and_id(self):
        old = self.request()
        receipt = self.store.submit(old)
        raw = self.store.row(receipt["task"])["request"]
        self.assertEqual(raw, dump(old))
        retry = await self.service.dispatch("delegate", {**old, "access": "project",
            "required_evidence": [], "adapter": "cue-antigravity", "references": []})
        self.assertEqual(receipt["task"], retry["task"])
        self.assertEqual(raw, self.store.row(retry["task"])["request"])
        with self.assertRaisesRegex(ValueError, "outro pedido"):
            self.store.submit({**old, "access": "text_only"})
        self.assertEqual(0, self.ctrl.target_calls)

    def test_effective_cli_policy_accepts_account_extras_and_refuses_missing_rule(self):
        policy = self.profile / ".gemini/antigravity-cli/settings.json"
        policy.parent.mkdir(parents=True)
        template = Path(__file__).resolve().parents[1] / "provider/settings.json"
        settings = json.loads(template.read_bytes())
        settings["theme"] = "custom"
        for valid in (True, False):
            if not valid:
                settings["permissions"]["deny"].remove("command(*)")
            raw = json.dumps(settings, indent=3).encode()
            policy.write_bytes(raw)
            if valid:
                check_account_policy(self.profile)
            else:
                with self.assertRaisesRegex(ValueError, "Política efetiva"):
                    check_account_policy(self.profile)
            self.assertEqual(policy.read_bytes(), raw)

    def test_service_requires_the_registered_mount_and_state_volume(self):
        project = "c" * 24
        ctrl = Controller({"project": project, "target": {"source": "F:/work/project"}})
        workspace = {"Destination": "/workspace", "Type": "bind", "Source": "/run/desktop/mnt/host/f/work/project"}
        state = {"Destination": "/state", "Type": "volume", "Name": "cue-" + project + "-state"}
        info = {"Mounts": [workspace, state],
                "Config": {"Labels": {"io.cue.project": project, "io.cue.role": "service"}}}
        with patch("cue.controller.os.environ", {**os.environ, "HOSTNAME": "fixture"}), \
             patch("cue.controller.docker", side_effect=lambda *args: json.dumps([info])):
            ctrl.verify_binding()
            workspace["Source"] = "F:/work/sibling"
            with self.assertRaisesRegex(ValueError, "montagem"):
                ctrl.verify_binding()
            workspace["Source"] = "F:/work/project"
            state["Name"] = "another-state"
            with self.assertRaisesRegex(ValueError, "volume"):
                ctrl.verify_binding()

    async def test_registered_test_log_retains_head_tail_and_confirms_execution(self):
        ctrl = Controller({"project": "a" * 24, "target": {"image": "fixture"}, "test": ["check"]})
        proc = Mock(wait=AsyncMock(return_value=125), returncode=125)
        proc.stdin.drain = AsyncMock()
        for prepared in True, False:
            proc.stdout = asyncio.StreamReader()

            def create(task, role, opts):
                if prepared:
                    marker = opts[opts.index("cue-test") + 1]
                    proc.stdout.feed_data((marker + "\n").encode())
                    proc.stdout.feed_data(b"first\n" + b"0123456789\n" * 100000 + b"last assertion\n")
                proc.stdout.feed_eof()
                return "fixture"

            state = dump({"Status": "exited", "Error": "", "ExitCode": 125})
            with patch.object(ctrl, "target"), patch.object(ctrl, "create", side_effect=create), \
                 patch.object(ctrl, "remove"), patch("cue.controller.docker", return_value=state), \
                 patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
                if not prepared:
                    with self.assertRaises(TestPreparationError):
                        await ctrl.test("task", {})
                    continue
                receipt = await ctrl.test("task", {})
                self.assertEqual(receipt["exit"], 125)
                self.assertTrue(receipt["truncated"])
                self.assertTrue(receipt["output"].startswith("first\n"))
                self.assertTrue(receipt["output"].endswith("last assertion\n"))
                self.assertLess(len(receipt["output"]), 32100)


if __name__ == "__main__":
    unittest.main()
