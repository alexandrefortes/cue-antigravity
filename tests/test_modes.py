import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
import uuid

from cue.controller import Controller, TestPreparationError, check_account_policy
from cue.service import Service
from cue.store import Store, dump


class FixtureController:
    def __init__(self, profile):
        self.profile = profile
        self.cfg = {"test": [sys.executable, "-B", "check.py"], "network": "demo", "signer": "demo"}
        self.copies = []
        self.context = None

    def task_directory(self, task):
        return self.profile / task

    async def provider(self, task, project, mode):
        self.context = (project, mode)
        return Mock(returncode=0)

    def seal_provider(self, task):
        pass

    async def test(self, task, files, network):
        self.copies.append((files, network))
        return {"exit": 9, "output": "test ran on final copy"}


class Peer:
    version = {"version": "1"}
    selection = {}
    stop = "end_turn"
    report_size = 3
    fragment_count = 1
    truncated = False
    total_errors = 0
    report = "OK"

    def __init__(self, proc, *, cwd, update, approve, diagnostic):
        self.p, self.cwd, self.update, self.approve = proc, cwd, update, approve

    async def start(self, previous):
        return previous or uuid.uuid4().hex

    async def configure(self, model, effort):
        self.selection = {"model": model, "effort": effort}

    async def close(self):
        pass

    async def turn(self, prompt):
        if self.cwd == "/project":
            self.update({"sessionUpdate": "tool_call", "toolCallId": "status", "kind": "execute",
                         "status": "completed", "rawInput": {"CommandLine": "git status --short"}})
        return self.report


class AccessModes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name)
        self.root = self.profile / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.source = self.root / "target.py"
        self.source.write_text("v = 1\n")
        self.store = Store(":memory:", "fixture")
        self.addCleanup(self.store.db.close)
        self.ctrl = FixtureController(self.profile)
        self.service = Service(self.store, self.root, self.ctrl, Peer)

    def request(self, **extra):
        return {"key": uuid.uuid4().hex, "goal": "Review the example", "expected": "Short answer",
                "scope": "investigate", **extra}

    async def consult(self, **extra):
        task = self.store.submit(self.request(**extra))["task"]
        self.assertEqual(self.store.claim(), task)
        await asyncio.wait_for(self.service.worker.run(task), 25)
        return await self.service.await_result(task)

    async def test_text_only_and_continuation_never_prepare_a_project(self):
        with patch("cue.worker.Snapshot", side_effect=AssertionError("project mounted")):
            first = await self.consult(access="text_only")
            sequel = await self.consult(previous=first["task"])
        self.assertEqual(first["state"], "completed")
        self.assertEqual(sequel["access"], "text_only")
        self.assertEqual(self.ctrl.context, (None, "text_only"))

    async def test_provider_quota_notice_cannot_be_a_successful_report(self):
        async def quota(_, prompt):
            return "⚠ Third-party quota reached. Resets in 2h."

        with patch.object(Peer, "turn", quota):
            reply = await self.consult(required_evidence=["test"])
        self.assertEqual((reply["state"], reply["reason"], reply["tests_run"]),
                         ("failed", "provider_quota", 0))
        self.assertEqual(self.ctrl.copies, [])

    async def test_native_turn_and_development_copy_are_independent(self):
        original = self.source.read_bytes()
        ready = await self.consult(required_evidence=["git"])
        self.assertEqual(ready["state"], "completed")
        self.assertEqual(ready["git_operations"], ["status"])
        ordinary_turn = Peer.turn

        async def edit(peer, prompt):
            target = self.ctrl.context[0] / "target.py"
            target.write_bytes(b"v = 3\n")
            return await ordinary_turn(peer, prompt)

        with patch.object(Peer, "turn", edit):
            proposed = await self.consult(scope="propose")
        self.assertEqual(proposed["state"], "completed", proposed)
        self.assertEqual(proposed["test_exit_codes"], [9])
        self.assertIn("proposal", proposed)
        self.assertEqual(self.source.read_bytes(), original)
        artifacts = self.ctrl.copies[-1][0]
        self.assertEqual(base64.b64decode(artifacts["target.py"][1]), b"v = 3\n")
        reviewed = await self.consult(previous=proposed["task"], required_evidence=["test"])
        self.assertEqual(reviewed["state"], "completed", reviewed)
        self.assertNotIn("proposal", reviewed)
        self.assertEqual(base64.b64decode(self.ctrl.copies[-1][0]["target.py"][1]), b"v = 3\n")
        self.source.write_text("concurrent work\n")
        stale = await self.consult(previous=reviewed["task"])
        self.assertEqual((stale["state"], stale["reason"]), ("failed", "workspace_changed"))

    async def test_registered_network_decision_is_bound_to_one_run(self):
        for decision, state in (("allow", "completed"), ("deny", "partial")):
            task = self.store.submit(self.request(required_evidence=["test"], test_network=True))["task"]
            self.assertEqual(self.store.claim(), task)
            pending = asyncio.create_task(self.service.worker.run(task))
            async with asyncio.timeout(10):
                while not (approval := self.store.status(task)["approval"]):
                    await asyncio.sleep(0.02)
            self.assertEqual(approval["operation"]["network"], "demo")
            args = {"id": approval["id"], "decision": decision, "signature": "fixture"}
            with patch("cue.service.verify_signature"):
                await self.service.dispatch("decision", args)
                with self.assertRaises(ValueError):
                    await self.service.dispatch("decision", args)
            await pending
            self.assertEqual(self.store.status(task)["state"], state)
        self.assertEqual([network for _, network in self.ctrl.copies], [True])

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
