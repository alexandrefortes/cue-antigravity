import asyncio
import base64
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from cue.controller import Controller
from cue.names import container_name

from cue.patches import patch_action
from cue.service import Service
from cue.store import Store, dump
from cue.worker import verify_signature
from cue.workspace import allowed, changes, digest, sensitive, stable_capture
from setup_cue import identity, install_package


def request(key, **extra):
    return dict(key=key, goal=key, expected="report", scope="investigate", **extra)


def file(data):
    return [0o644, base64.b64encode(data).decode()]


class Contract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "state.db"
        self.s = Store(self.path, "project")
        self.addCleanup(self.s.db.close)

    def test_concurrent_admission_and_lost_receipt(self):
        def submit_or_claim(key):
            s = Store(self.path, "project")
            try:
                return s.claim() if key is None else s.submit(request(key))["task"]
            finally:
                s.db.close()

        with concurrent.futures.ThreadPoolExecutor(8) as workers:
            ids = list(workers.map(submit_or_claim, ["same"] * 6 + ["two", "three", "four", "five"]))
            self.assertEqual(5, len(set(ids)))
            claimed = [x for x in workers.map(submit_or_claim, [None] * 8) if x]
        self.assertEqual(4, len(set(claimed)))
        self.assertEqual(
            1, self.s.db.execute("SELECT count(*) FROM tasks WHERE state='queued'").fetchone()[0]
        )
        with self.assertRaises(ValueError):
            self.s.submit({**request("same"), "goal": "different"})

    def test_permission_is_bound_once_to_request_and_session(self):
        task = self.s.submit(request("review"))["task"]
        self.s.claim()
        self.s.db.execute("UPDATE tasks SET session='s1' WHERE id=?", (task,))
        a = self.s.permission(task, {"path": "x", "action": "write", "after": "hash"})
        seen = []

        def verifier(message, signature):
            seen.append(json.loads(message))

        for _ in range(4):
            self.s.submit(request("q" + str(_)))
            self.s.claim()
        self.assertIsNone(self.s.claim())
        with self.assertRaises(ValueError):
            self.s.decide(a["id"], "allow", "fake", lambda m, s: verify_signature("", m, s))
        self.s.decide(a["id"], "deny", "fixture", verifier)
        self.assertEqual(seen, [{"request": a, "decision": "deny"}])
        with self.assertRaises(ValueError):
            self.s.decide(a["id"], "allow", "fixture", verifier)
        a2 = self.s.permission(task, {"action": "test", "argv": ["check"], "network": "dev"})
        self.s.decide(a2["id"], "allow", "fixture", verifier)
        a3 = self.s.permission(task, {"action": "write", "path": "y"})
        self.s.cancel(task)
        with self.assertRaises(ValueError):
            self.s.decide(a3["id"], "allow", "fixture", verifier)
        self.s.finish(task, "completed", {"report": "late"})
        self.assertEqual(self.s.status(task)["state"], "cancelled")

    def test_restart_keeps_checkpoints_and_serializes_continuations(self):
        # A later connection reopens the same SQLite records after a worker loss.
        original = self.s.submit(request("review"))["task"]
        self.s.claim()
        self.s.db.execute("UPDATE tasks SET session='native' WHERE id=?", (original,))
        self.s.finish(original, "completed", {"report": "ok"})
        children = [self.s.submit(request(str(i), previous=original))["task"] for i in range(2)]
        self.assertEqual(children[0], self.s.claim())
        self.assertIsNone(self.s.claim())
        self.s.db.execute(
            "UPDATE tasks SET result=? WHERE id=?", (dump({"tests": [{"exit": 8}]}), children[0])
        )
        self.s.recover()
        self.assertEqual("uncertain", self.s.status(children[0])["state"])
        self.assertEqual(8, json.loads(self.s.row(children[0])["result"])["tests"][0]["exit"])
        self.assertEqual("completed", self.s.status(original)["state"])

    def test_valid_software_signature_cannot_substitute_for_human_presence(self):
        key = self.root / "temporary-fixture-key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
            capture_output=True,
        )
        public = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        message = b"synthetic approval fixture"
        signature = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-n", "cue-operation", "-f", str(key)],
            input=message,
            capture_output=True,
            check=True,
        ).stdout.decode()
        with self.assertRaises(ValueError):
            verify_signature(public, message, signature)

    def test_capture_unborn_index_and_ignored_files(self):
        root = self.root / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_bytes(b"cache/\n")
        (root / "change").write_bytes(b"before")
        subprocess.run(["git", "-C", str(root), "add", "change"], check=True)
        (root / "change").write_bytes(b"edited")
        (root / "new").write_bytes(b"new")
        (root / "cache").mkdir()
        (root / "cache" / "x").touch()
        (root / ".env").write_text("irrelevant fixture")
        index = (root / ".git/index").read_bytes()
        s = stable_capture(root)
        self.assertIsNone(s["git"]["head"])
        self.assertIn("+before", s["git"]["staged"])
        self.assertIn("+edited", s["git"]["unstaged"])
        self.assertEqual({"change", "new", ".gitignore"}, set(s["files"]))
        self.assertEqual(index, (root / ".git/index").read_bytes())
        for name in [
            "../x",
            "src/.git/config",
            "C:/etc",
            "a\\b",
            "folder/.env.prod",
            ".codex/config.toml",
        ]:
            self.assertFalse(allowed(name), name)

    def test_archive_exclusion_covers_index_diff_and_snapshot(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        archive = self.root / "archive.bin"
        archive.write_bytes(b"old archive data")
        subprocess.run(["git", "-C", str(self.root), "add", "archive.bin"], check=True)
        archive.write_bytes(b"oversized archive" * 150000)
        (self.root / "example.py").write_text("project code")
        snapshot = stable_capture(self.root, ["archive.bin"])
        self.assertIn("example.py", snapshot["files"])
        self.assertNotIn("archive.bin", snapshot["files"])
        self.assertNotIn("archive.bin", snapshot["index"])
        self.assertNotIn("archive.bin", dump(snapshot["git"]))
        self.assertFalse(allowed("ARCHIVE.BIN", ["archive.bin"]))
        self.assertFalse(allowed("archive.bin/inside", ["archive.bin"]))
        self.assertTrue(allowed("archive.binary", ["archive.bin"]))

    def test_short_escaped_example_and_other_pem_headers(self):
        header, end = b"-----BEGIN PRIVATE KEY-----", b"-----END PRIVATE KEY-----"
        example = header + rb"\naGVsbG8=\n" + end
        self.assertFalse(sensitive(example))
        self.assertTrue(sensitive(header))
        self.assertTrue(sensitive(header + rb"\n" + b"A" * 64 + rb"\n" + end))
        self.assertTrue(sensitive(example + b"\n" + header))
        self.assertTrue(sensitive(example + b"\nghp_" + b"x" * 40))

    def test_partial_apply_recover_without_repeating_a_write(self):
        root = self.root / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "old").write_bytes(b"old")
        (root / "binary").write_bytes(b"\x00\xff")
        base = stable_capture(root)
        new = dict(base["files"])
        new.update(binary=file(b"\x00\x02"), created=file(b"new"))
        del new["old"]
        delta = changes(base["files"], new)
        t = self.s.submit(request("patch"))["task"]
        self.s.claim()
        self.s.finish(
            t,
            "completed",
            {"report": "check"},
            {"delta": delta, "index": base["index"], "base": digest(base)},
        )
        pid = self.s.status(t)["proposal"]["id"]
        with self.assertRaisesRegex(ValueError, "fora do escopo"):
            patch_action(self.s, root, t, pid, "apply", ["binary"])
        self.assertEqual("pending", self.s.status(t)["proposal"]["state"])
        link = os.link

        def interrupt(staged, dest):
            if dest.name == "created":
                raise KeyboardInterrupt()
            return link(staged, dest)

        with patch("cue.patches.os.link", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                patch_action(self.s, root, t, pid, "apply")
        self.s.recover()
        self.assertEqual(patch_action(self.s, root, t, pid, "apply")["state"], "interrupted")
        (root / "binary").write_bytes(b"human")
        self.assertEqual(patch_action(self.s, root, t, pid, "resume")["state"], "conflict")
        self.assertEqual((root / "binary").read_bytes(), b"human")
        (root / "binary").write_bytes(b"\x00\x02")
        self.assertEqual(patch_action(self.s, root, t, pid, "resume")["state"], "applied")
        self.assertEqual((root / "created").read_bytes(), b"new")
        self.assertFalse((root / "old").exists())
        self.assertFalse(list(root.glob(".cue-*")))
        self.assertEqual(patch_action(self.s, root, t, pid, "apply")["state"], "applied")
        self.assertFalse((root / ".git/index").exists())

    def test_project_binding_and_catalog_merge(self):
        root = self.root / "project"
        market = root / ".agents/plugins/marketplace.json"
        market.parent.mkdir(parents=True)
        other = {"name": "existing"}
        market.write_text(json.dumps({"name": "shared", "plugins": [other]}))
        config = root / ".codex/config.toml"
        config.parent.mkdir()
        config.write_bytes(b'# existing\n[plugins."other@shared"]\nenabled = false\n')
        install_package(root, identity(root))
        installed = (config.read_bytes(), market.read_bytes())
        install_package(root, identity(root))
        self.assertEqual(installed, (config.read_bytes(), market.read_bytes()))
        self.assertIn(other, json.loads(market.read_bytes())["plugins"])
        self.assertIn(b"enabled = false", config.read_bytes())
        with self.assertRaises(ValueError):
            Store(self.path, "different")

    def test_existing_legacy_catalog_and_previous_installer_upgrade(self):
        for initial_install in (True, False):
            root = self.root / str(initial_install)
            root.mkdir()
            project = identity(root)
            primary = root / ".agents/plugins/marketplace.json"
            legacy = root / ".claude-plugin/marketplace.json"
            if initial_install:
                install_package(root, project)
                self.assertTrue(primary.is_file())
            legacy.parent.mkdir()
            first = {"name": "english", "source": {"source": "local", "path": "./english"}}
            original = {"name": "existing", "interface": {"displayName": "My catalog"}, "plugins": [first]}
            legacy.write_text(json.dumps(original))
            install_package(root, project)
            if initial_install:
                # A catalog introduced later cannot rename the bound package or switch its marketplace.
                self.assertEqual(original, json.loads(legacy.read_bytes()))
                self.assertEqual("cue", json.loads(primary.read_bytes())["plugins"][0]["name"])
                self.assertIn("cue@cue-", (root / ".codex/config.toml").read_text())
                continue
            self.assertFalse(primary.exists())
            current = json.loads(legacy.read_bytes())
            self.assertEqual(original["interface"], current["interface"])
            self.assertEqual([first], current["plugins"][:-1])
            self.assertEqual("cue-" + project, current["plugins"][-1]["name"])
            settings = root / ".codex/config.toml"
            self.assertNotIn("cue@cue-", settings.read_text())
            before = (legacy.read_bytes(), settings.read_bytes())
            install_package(root, project)
            self.assertEqual(before, (legacy.read_bytes(), settings.read_bytes()))

    def test_two_user_catalogs_and_customized_cue_catalog(self):
        root = self.root
        project = identity(root)
        install_package(root, project)
        primary = root / ".agents/plugins/marketplace.json"
        custom = json.loads(primary.read_bytes())
        custom["plugins"].append({"name": "other"})
        primary.write_text(json.dumps(custom))
        legacy = root / ".claude-plugin/marketplace.json"
        legacy.parent.mkdir()
        legacy.write_bytes(b'{"name":"older","plugins":[]}')
        before = (primary.read_bytes(), legacy.read_bytes())
        install_package(root, project)
        self.assertEqual(before, (primary.read_bytes(), legacy.read_bytes()))

    def test_container_names_and_legacy_cleanup(self):
        project = "b" * 24
        task, cid = "c" * 32, "d" * 64
        source = "C:/work/Revisão Técnica"
        name = container_name(source, project, "test")
        self.assertEqual("cue-revisao-tecnica-test-" + project, name)
        self.assertEqual(name, container_name(source.replace("/", "\\"), project, "test"))
        self.assertNotEqual(name, container_name(source, "a" * 24, "test"))
        self.assertRegex(container_name("/work/東京", project, "login"), "^cue-projeto-login-")
        ctrl = Controller({"project": project, "provider": "provider", "target": {"source": source, "image": "image"}})
        for display in (name + "-" + task + "-" + task, f"cue-{project}-{task}-test-{task}"):
            info = {"Id": cid, "Name": "/" + display, "Config": {"Labels": ctrl.labels(task)}, "Image": "image"}
            with patch("cue.controller.docker", return_value=json.dumps([info])) as engine:
                ctrl.remove(task, cid)
                engine.assert_called_with("rm", "-f", cid)
                info["Config"]["Labels"]["io.cue.project"] = "a" * 24
                engine.return_value = json.dumps([info])
                with self.assertRaises(ValueError):
                    ctrl.remove(task, cid)
                self.assertEqual(3, engine.call_count)

    def test_cleanup_failure_retried_without_losing_result(self):
        t = self.s.submit(request("a"))["task"]
        self.s.claim()
        self.s.finish(t, "completed", {"report": "kept"})

        class Controller:
            attempts = 0

            def cleanup(self, task):
                self.attempts += 1
                if self.attempts == 1:
                    raise OSError("test interruption")

        ctrl = Controller()

        async def check():
            service = Service(self.s, self.root, ctrl)
            await service.tick()
            self.assertEqual("pending", self.s.status(t)["cleanup"])
            self.s.recover()
            await service.tick()
            self.assertEqual("clean", self.s.status(t)["cleanup"])
            self.assertEqual(
                "kept", (await service.dispatch("result", {"task": t}))["result"]["report"]
            )
            with self.assertRaises(ValueError):
                await service.dispatch("list", {"project": "B"})

        asyncio.run(check())

    def test_network_grant_allows_only_one_registered_test(self):
        root = self.root / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)

        class Runner:
            cfg = {"signer": "test-only", "network": "fixture-net", "test": ["check"]}

            def target(self):
                return "fixture"

            async def provider(self, task):
                return None

            async def test(self, task, files, network=False):
                calls.append(network)
                return {"argv": ["check"], "exit": 0, "output": "fixture"}

        class Peer:
            version = {"name": "fixture"}

            def __init__(self, process):
                self.steps = iter(
                    [
                        {"action": "git"},
                        {"action": "test", "network": True},
                        {"action": "test", "network": True},
                        {"action": "test"},
                        {"action": "final", "report": "checked"},
                    ]
                )

            async def start(self, previous):
                return "fixture-session"

            async def turn(self, prompt):
                return next(self.steps)

            async def close(self):
                pass

        calls = []

        async def run():
            svc = Service(self.s, root, Runner(), Peer)
            task = (await svc.dispatch("delegate", request("net")))["task"]
            await svc.tick()
            for decision in ("allow", "deny"):
                async with asyncio.timeout(10):
                    while not (a := self.s.status(task)["approval"]):
                        await asyncio.sleep(0.02)
                self.assertEqual(a["operation"]["argv"], ["check"])
                with patch("cue.service.verify_signature") as fake_signature:
                    await svc.dispatch(
                        "decision", {"id": a["id"], "decision": decision, "signature": "fixture"}
                    )
                    fake_signature.assert_called_once()
                with self.assertRaises(ValueError):
                    await svc.dispatch(
                        "decision", {"id": a["id"], "decision": "allow", "signature": "fixture"}
                    )
            await asyncio.wait_for(svc.jobs[task], 5)
            self.assertEqual(self.s.status(task)["state"], "completed")
            self.assertEqual(calls, [True, False])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
