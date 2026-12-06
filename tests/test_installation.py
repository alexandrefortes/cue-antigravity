import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cue.installation as install
import setup_cue
from setup_cue import IDLE_SQL, LOCK_HELPER, identity


class TargetDiscovery(unittest.TestCase):
    def test_other_container_removed_during_inspection(self):
        root = Path.cwd()
        live, gone = "1"*64, "2"*64
        row = {"Name": "/workspace-dev", "Config":{"Labels":{}}, "Image":"image",
               "Mounts":[{"Type":"bind","Source":str(root),"Destination":"/workspace"}]}
        result = subprocess.CompletedProcess([], 1, json.dumps([row]), "Error: No such container: "+gone)
        with patch("setup_cue.docker", return_value=live+"\n"+gone), \
             patch("setup_cue.subprocess.run", return_value=result):
            self.assertEqual([t["container"] for t in setup_cue.targets(root)], ["workspace-dev"])
            result.stderr = "permission denied"
            with self.assertRaisesRegex(ValueError, "permission denied"):
                setup_cue.targets(root)


class ProjectInstallation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = identity(self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.market = self.root / install.CATALOGS[1]
        self.market.parent.mkdir(parents=True)
        self.b = install.binding(self.root, self.project, "shared")
        self.neighbor = {"name": "english", "source": {"source": "local", "path": "./plugins/english"}}
        self.extra = {"name": "second", "x-owner": 18}
        self.manifest = {"name": "shared", "interface": {"displayName": "Meu catálogo"},
                         "plugins": [self.neighbor, self.extra]}
        self.config = self.root / ".codex/config.toml"
        self.config.parent.mkdir()
        self.other_config = b'# my plugin\r\n[plugins."english@shared"]\r\nenabled = true\r\n'
        self.config.write_bytes(self.other_config)
        self.save_catalog()
        (self.root / "tracked.txt").write_text("index")
        subprocess.run(["git", "-C", str(self.root), "add", "tracked.txt"], check=True)
        (self.root / "tracked.txt").write_text("unsaved by user")
        self.index = (self.root / ".git/index").read_bytes()

    def save_catalog(self):
        self.market.write_bytes(install.formatted(self.manifest).replace(b"\n", b"\r\n"))

    def legacy(self):
        tree = self.root / install.LEGACY
        tree.mkdir()
        (tree / "binding.json").write_bytes(json.dumps(self.b).encode())
        # The 0.2.3 installer copies this file byte-for-byte.
        mcp = (install.SOURCE / "mcp.json").read_bytes()
        self.assertEqual(install.sha(mcp), install.RELEASE_023["mcp.json"])
        (tree / "mcp.json").write_bytes(mcp)
        (tree / "bridge.mts").write_bytes(b"// customized")
        (tree / "memo.txt").write_bytes(b"not installed by Cue")
        item = install.catalog_entry(self.b["package"])
        item["source"].update(path="./.cue-plugin", label="keep")
        item.update(category="Custom", custom={"deep": [1, 2]})
        self.manifest["plugins"].insert(1, item)
        self.save_catalog()
        self.config.write_bytes(self.other_config +
            (f'\r\n[plugins."{self.b["package"]}@shared"]\r\nenabled = true\r\ncustom = 42\r\n').encode())
        return tree

    def check_index(self):
        self.assertEqual((self.root / ".git/index").read_bytes(), self.index)
        self.assertEqual((self.root / "tracked.txt").read_text(), "unsaved by user")

    def test_fresh_install_uninstall_twice_preserves_neighbors_and_owned_exclusion(self):
        exclude = self.root / ".git/info/exclude"
        original_exclude = exclude.read_bytes()
        self.assertEqual(install.install_package(self.root, self.project), self.market)
        self.assertTrue((self.root / install.PACKAGE / "bridge.mts").exists())
        self.assertIn(install.EXCLUDE_LINE, exclude.read_bytes().splitlines())
        tree = self.root / install.PACKAGE
        (tree / "memo").write_text("mine")
        (tree / "bridge.mts").write_text("// edited")
        for _ in range(2):
            messages = io.StringIO()
            with contextlib.redirect_stdout(messages):
                install.uninstall_package(self.root, self.project)
            self.assertIn(str(tree / "memo"), messages.getvalue())
            self.assertIn(str(tree / "bridge.mts"), messages.getvalue())
        self.assertEqual("mine", (tree / "memo").read_text())
        self.assertEqual("// edited", (tree / "bridge.mts").read_text())
        self.assertEqual(self.manifest, json.loads(self.market.read_bytes()))
        self.assertEqual(self.other_config, self.config.read_bytes())
        self.assertEqual(original_exclude, exclude.read_bytes())
        self.check_index()

    def test_binding_migration_resumes_before_and_after_catalog_switch(self):
        tree = self.legacy()
        config = self.config.read_bytes()
        expected = self.manifest
        expected["plugins"][1]["source"]["path"] = "./plugins/cue-antigravity"
        original_edit = install.edit
        def before_switch(root, path, transform):
            if path == self.market:
                raise KeyboardInterrupt
            return original_edit(root, path, transform)
        with patch.object(install, "edit", before_switch), self.assertRaises(KeyboardInterrupt):
            install.install_package(self.root, self.project)
        self.assertEqual("./.cue-plugin", json.loads(self.market.read_bytes())["plugins"][1]["source"]["path"])
        self.assertTrue((self.root / install.PACKAGE / "binding.json").is_file())
        with patch.object(install, "prune", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            install.install_package(self.root, self.project)
        self.assertEqual(expected, json.loads(self.market.read_bytes()))
        self.assertIn(b"\r\n", self.market.read_bytes())
        self.assertTrue((tree / "mcp.json").is_file())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            install.install_package(self.root, self.project)
        self.assertFalse((tree / "mcp.json").exists())
        self.assertFalse((tree / "binding.json").exists())
        self.assertIn(str(tree / "bridge.mts"), out.getvalue())
        self.assertIn(str(tree / "memo.txt"), out.getvalue())
        self.assertEqual((tree / "bridge.mts").read_bytes(), b"// customized")
        self.assertEqual(config, self.config.read_bytes())
        def snapshot():
            return {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        with contextlib.redirect_stdout(io.StringIO()):
            install.install_package(self.root, self.project)
        self.assertEqual(before, snapshot())
        self.check_index()

    def test_occupied_target_and_moved_binding(self):
        self.legacy()
        dest = self.root / install.PACKAGE
        dest.mkdir(parents=True)
        (dest / "plugin.json").write_text('{"name":"someone-else"}')
        before = self.market.read_bytes()
        with self.assertRaisesRegex(ValueError, "ocupado"):
            install.install_package(self.root, self.project)
        (dest / "binding.json").write_text(json.dumps({**self.b, "root": "/moved"}))
        with self.assertRaisesRegex(ValueError, "outro projeto"):
            install.install_package(self.root, self.project)
        self.assertEqual(self.market.read_bytes(), before)
        self.assertEqual((dest / "plugin.json").read_text(), '{"name":"someone-else"}')
        self.check_index()

    def test_concurrent_change_to_catalog_is_applied_to_displaced_bytes(self):
        self.legacy()
        rename = os.rename
        def interleave(src, dest, *args, **kwargs):
            if src == self.market and dest == install.backup_name(self.root, self.market):
                data = json.loads(self.market.read_bytes())
                data["plugins"][0]["edited"] = True
                self.market.write_bytes(install.formatted(data))
            return rename(src, dest, *args, **kwargs)
        with patch("os.rename", interleave), contextlib.redirect_stdout(io.StringIO()):
            install.install_package(self.root, self.project)
        data = json.loads(self.market.read_bytes())
        self.assertTrue(data["plugins"][0]["edited"])
        self.assertEqual(data["plugins"][1]["source"]["path"], "./plugins/cue-antigravity")

    def test_personal_install_and_upgrade_leave_existing_project_catalog_untouched(self):
        for action in ("install", "refresh-plugin", "upgrade"):
            with self.subTest(action=action):
                root = self.root / action
                root.mkdir()
                subprocess.run(["git", "init", "-q", str(root)], check=True)
                project = identity(root)
                b = install.binding(root, project, "shared")
                old = root / install.LEGACY
                old.mkdir()
                (old / "binding.json").write_text(json.dumps(b))
                market = root / install.CATALOGS[1]
                market.parent.mkdir()
                item = install.catalog_entry(b["package"])
                item["source"]["path"] = "./.cue-plugin"
                market.write_text(json.dumps({"name": "shared", "plugins": [self.neighbor, item]}))
                argv = ["setup_cue.py", action, "--root", str(root), "--service-image", "validated-image"]
                original = market.read_bytes()
                profile = self.root / "personal"
                candidate = {"version": "candidate", "provider": "fixture"}
                with (patch("sys.argv", [*argv, "--profile", str(profile)]),
                      patch("cue.runtime.configure_install", return_value=candidate) as images,
                      patch("cue.personal.install_personal") as publish,
                      contextlib.redirect_stdout(io.StringIO())):
                    setup_cue.main()
                images.assert_called_once_with(profile, "validated-image", "cue-antigravity:local", publish=False)
                publish.assert_called_once_with(profile, None)
                self.assertEqual(candidate, json.loads((profile / "cue/runtime.json").read_bytes()))
                self.assertEqual(original, market.read_bytes())
                self.assertFalse((root / install.PACKAGE).exists())
                self.assertEqual(b, json.loads((old / "binding.json").read_bytes()))

    def test_uninstall_with_root_only_removes_legacy_registration(self):
        profile = self.root / "profile"
        args = ["setup_cue.py", "uninstall", "--root", str(self.root), "--profile", str(profile)]
        with (patch("sys.argv", args), patch("cue.personal.uninstall_personal") as personal,
              patch("cue.legacy_cleanup.cleanup_legacy", return_value=[]) as legacy,
              contextlib.redirect_stdout(io.StringIO())):
            setup_cue.main()
        personal.assert_not_called()
        legacy.assert_called_once_with(profile, roots=[self.root.resolve()])

    def test_explicit_local_disable_and_existing_git_exclusion_survive(self):
        old = self.legacy()
        self.config.write_bytes(self.config.read_bytes().replace(b"enabled = true\r\ncustom", b"enabled = false\r\ncustom"))
        config = self.config.read_bytes()
        exclude = self.root / ".git/info/exclude"
        exclude.write_bytes(install.EXCLUDE_LINE + b"\r\n# local\r\n")
        with contextlib.redirect_stdout(io.StringIO()):
            install.install_package(self.root, self.project)
            install.uninstall_package(self.root, self.project)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(exclude.read_bytes(), install.EXCLUDE_LINE + b"\r\n# local\r\n")
        self.assertTrue((old / "memo.txt").is_file())

    def test_uninstall_partial_needs_identity_and_keeps_unbound_directories(self):
        tree = self.legacy()
        (tree / "binding.json").unlink()
        self.config.unlink()
        home = self.root / "isolated-home"
        home.mkdir()
        with patch("cue.installation.os.environ", {**os.environ, "CODEX_HOME": str(home)}):
            with self.assertRaisesRegex(ValueError, "comprovar"):
                install.uninstall_package(self.root, self.project)
            with contextlib.redirect_stdout(io.StringIO()):
                install.uninstall_package(self.root, self.project, verified=True)
                install.uninstall_package(self.root, self.project)
        self.assertTrue((tree / "mcp.json").is_file())
        self.assertEqual([self.neighbor, self.extra], json.loads(self.market.read_bytes())["plugins"])

    def test_idle_guard_blocks_admission_and_allows_pending_proposal(self):
        dbfile = self.root / "tasks.sqlite"
        from cue.store import Store
        store = Store(dbfile, self.project)
        self.addCleanup(store.db.close)
        request = dict(key="key", goal="read", expected="ok", scope="investigate")
        tid = store.submit(request)["task"]
        self.assertEqual(1, store.db.execute(IDLE_SQL).fetchone()[0])
        store.claim()
        store.finish(tid, "completed", {"report": "ok"}, {"delta": {}, "index": {}, "base": "base"})
        self.assertEqual(1, store.db.execute(IDLE_SQL).fetchone()[0])
        store.db.execute("UPDATE tasks SET cleanup='clean'")
        self.assertEqual(0, store.db.execute(IDLE_SQL).fetchone()[0])
        store.db.execute("UPDATE proposals SET state='applying'")
        self.assertEqual(1, store.db.execute(IDLE_SQL).fetchone()[0])
        store.db.execute("UPDATE proposals SET state='pending'")
        script = LOCK_HELPER.replace("file:/state/tasks.sqlite", dbfile.as_uri())
        with subprocess.Popen([sys.executable, "-B", "-c", script, self.project, IDLE_SQL],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as guard:
            try:
                self.assertEqual(b"idle", guard.stdout.readline().strip())
                store.db.execute("PRAGMA busy_timeout=100")
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    store.submit({**request, "key": "late"})
            finally:
                guard.stdin.close()
                guard.wait(timeout=10)
        self.assertEqual(tid, store.submit(request)["task"])
        self.assertEqual("pending", store.status(tid)["proposal"]["state"])
