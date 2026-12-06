"""Project access, version checks, compact proposals and the mounted link boundary."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cue.patches import patch_action
from cue.store import Store
from cue.snapshot import Snapshot
from cue import workspace
from cue.workspace import ProjectView, WorkspaceChanged, text_page


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"
        self.root.mkdir()
        self.git("init", "-q")
        self.view = ProjectView(self.root, ["private"])

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True).stdout

    def native_evidence(self):
        with tempfile.TemporaryDirectory(dir=self.tmp.name) as folder:
            target = Path(folder) / "snapshot"
            Snapshot(self.root, target, ["private"]).prepare()
            def run(*args):
                return subprocess.check_output(["git", *args], cwd=target).decode()
            return {"status": run("status", "--short", "--untracked-files=all"),
                    "staged": run("diff", "--cached"), "unstaged": run("diff")}

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def store_proposal(self, name, before, after):
        store = Store(":memory:", "test")
        self.addCleanup(store.db.close)
        request = {"key": "propose", "scope": "fix", "goal": "test", "expected": "test"}
        tid = store.submit(request)["task"]
        store.claim()
        item = lambda data: None if data is None else [0o644, base64.b64encode(data).decode()]
        delta = {name: {"before": item(before), "after": item(after)}}
        store.finish(tid, "completed", {"report": "done"}, {"delta": delta, "index": {}, "base": "sample"})
        return store, tid, store.status(tid)["proposal"]["id"]

    def test_discovery_skills_sibling_plugin_and_concrete_ignored_read(self):
        self.put(".gitignore", b"vendor/\n")
        skill = ".agents/skills/example/SKILL.md"
        sibling = "plugins/sibling/reader.py"
        self.put(skill, b"see vendor/known.txt")
        self.put(sibling, b"tracked")
        self.git("add", sibling)
        self.put("new.py", b"new")
        self.put("vendor/known.txt", b"ignored evidence")
        self.put("vendor/unknown.txt", b"unmentioned")
        for name in ("private/x", "plugins/cue-antigravity/bridge.mts",
                     ".env.example", "cache/credentials.json", "config/secrets.yaml"):
            self.put(name, b"denied")
            with self.assertRaises(ValueError):
                self.view.read(name)
        directory_items = workspace._directory_items
        def watched(root, folder, excluded):
            if folder.name in ("cue-antigravity", "vendor", "private"):
                self.fail("Discovered a reserved or ignored directory")
            return directory_items(root, folder, excluded)
        with patch.object(workspace, "_directory_items", watched):
            self.assertEqual(self.view.discover(), sorted([skill, sibling, "new.py", ".gitignore"]))
        with patch("cue.workspace._collect", side_effect=AssertionError("unexpected capture")):
            contents = base64.b64decode(self.view.read(skill)[1]).decode()
            self.view.add_reference(contents, source=skill)
            self.assertEqual(b"ignored evidence", base64.b64decode(self.view.read("vendor/known.txt")[1]))
            self.view.read(sibling)
            with self.assertRaises(ValueError):
                self.view.read("vendor/unknown.txt")
            for denied in ("vendor/known.txt", skill, ".claude-plugin/marketplace.json", ".codex/config.toml"):
                with self.assertRaises(ValueError):
                    self.view.verify_write(denied)
        self.assertEqual({skill, sibling, "vendor/known.txt"}, set(self.view.versions))
        materialized = self.view.materialize()
        self.assertIn("vendor/known.txt", materialized["files"])
        self.assertNotIn("vendor/unknown.txt", materialized["files"])
        self.assertNotIn("git", materialized)

    def test_project_agent_and_codex_files_are_visible_to_git_and_read_only(self):
        tracked = [".agents/plugins/marketplace.json", ".codex/config.toml"]
        untracked = [".agents/tools/nested/helper.py", ".codex/skills/nested/SKILL.md"]
        for name in tracked:
            self.put(name, ("staged " + name + "\n").encode())
        self.git("add", "--", *tracked)
        for name in tracked + untracked:
            self.put(name, ("current " + name + "\n").encode())
        index = (self.root / ".git/index").read_bytes()
        self.assertEqual(sorted(tracked + untracked), self.view.discover())
        evidence = self.native_evidence()
        for name in tracked:
            self.assertIn("AM " + name, evidence["status"])
            self.assertIn("+staged " + name, evidence["staged"])
            self.assertIn("+current " + name, evidence["unstaged"])
        for name in untracked:
            self.assertIn("?? " + name, evidence["status"])
        for name in tracked + untracked:
            with self.subTest(name=name):
                self.assertEqual(("current " + name + "\n").encode(), base64.b64decode(self.view.read(name)[1]))
                with self.assertRaises(ValueError):
                    self.view.verify_write(name)
        self.assertEqual(index, (self.root / ".git/index").read_bytes())

    def test_only_referenced_distributed_files_can_be_opened_in_cue_package(self):
        prefix = "plugins/cue-antigravity/"
        distributed = [prefix + name for name in ("plugin.json", "mcp.json", "bridge.mts", "skills/investigar/SKILL.md")]
        local = [prefix + name for name in ("binding.json", "custom.md", "skills/custom/SKILL.md")]
        for name in distributed + local:
            self.put(name, b"staged\n")
        self.git("add", "--", *distributed, *local)
        for name in distributed + local:
            self.put(name, ("private worktree fixture " + name).encode())
        names = self.view.discover()
        git = self.native_evidence()
        snapshot = self.view.materialize()
        for name in distributed + local:
            with self.subTest(name=name):
                self.assertNotIn(name, names)
                self.assertNotIn(name, json.dumps(git))
                self.assertNotIn(name, snapshot["files"])
                self.assertNotIn(name, snapshot["index"])
                with self.assertRaises(ValueError):
                    self.view.read(name)
        parent_reference = ProjectView(self.root, references=[prefix.rstrip("/")])
        with self.assertRaises(ValueError):
            parent_reference.read(distributed[0])
        requested = ProjectView(self.root, references=distributed + local)
        for name in distributed:
            self.assertEqual(("private worktree fixture " + name).encode(), base64.b64decode(requested.read(name)[1]))
        for name in local:
            with self.assertRaises(ValueError):
                requested.read(name)
        for name in distributed + local:
            with self.assertRaises(ValueError):
                requested.verify_write(name)
        self.assertEqual(set(distributed), set(requested.versions))
        self.assertTrue(set(distributed).isdisjoint(requested.discover()))
        self.assertNotIn(prefix, json.dumps(self.native_evidence()))
        snapshot = requested.materialize()
        self.assertTrue(set(distributed).isdisjoint(snapshot["files"]))
        self.assertTrue(set(distributed).isdisjoint(snapshot["index"]))
        self.git("add", "--", distributed[0])
        with self.assertRaises(WorkspaceChanged):
            requested.materialize()

    def test_project_metadata_and_distributed_files_obey_general_read_rules(self):
        ignored = ".codex/generated/known.md"
        excluded = ".agents/notes/restricted.md"
        sensitive = ".agents/notes/provider.md"
        credentials = ".codex/auth.json"
        package_skill = "plugins/cue-antigravity/skills/investigar/SKILL.md"
        self.put(".gitignore", b".codex/generated/\n")
        secret = b"ghp_" + b"x" * 32
        self.put(sensitive, secret)
        self.put(ignored, b"referenced")
        self.put(excluded, b"explicitly excluded")
        self.put(credentials, b"reserved filename")
        self.put(package_skill, secret)
        paths = [ignored, excluded, sensitive, credentials, package_skill]
        view = ProjectView(self.root, excluded=[excluded])
        self.assertTrue({ignored, excluded, credentials, package_skill}.isdisjoint(view.discover()))
        for name in paths:
            with self.assertRaises(ValueError):
                view.read(name)
        view = ProjectView(self.root, excluded=[excluded], references=paths)
        self.assertEqual(b"referenced", base64.b64decode(view.read(ignored)[1]))
        for name in paths[1:]:
            with self.assertRaises(ValueError):
                view.read(name)
        self.put(package_skill, b"ordinary skill")
        with self.assertRaises(ValueError):
            ProjectView(self.root, excluded=[package_skill], references=[package_skill]).read(package_skill)
        self.assertNotIn(secret.decode(), json.dumps(self.native_evidence()))

    def test_changed_worktree_or_index_refuses_materialization_and_continuation(self):
        self.put("readme", b"original")
        self.view.read("readme")
        self.put("unread", b"unrelated")
        self.view.verify()
        child = ProjectView(self.root, versions=self.view.versions)
        self.git("add", "readme")
        with self.assertRaises(WorkspaceChanged):
            child.verify()
        with self.assertRaises(WorkspaceChanged):
            self.view.materialize()
        view = ProjectView(self.root)
        view.read("readme")
        self.put("readme", b"modified")
        with self.assertRaises(WorkspaceChanged):
            view.read("readme")
        with self.assertRaises(WorkspaceChanged):
            view.materialize()
        view = ProjectView(self.root)
        view.verify_write("new.py")
        self.put("new.py", b"human")
        with self.assertRaises(WorkspaceChanged):
            view.materialize()

    def test_unavailable_file_and_secret_removed_from_history(self):
        self.put("data.bin", b"x" * (2*1024*1024+1))
        secret = b"ghp_" + b"a"*32
        self.put("notes", b"historic " + secret)
        self.git("add", "notes")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "fixture")
        self.put("notes", b"shareable\n")
        self.assertEqual(b"shareable\n", base64.b64decode(self.view.read("notes")[1]))
        materialized = self.view.materialize()
        self.assertIn("data.bin", materialized["unavailable"])
        self.assertNotIn("data.bin", materialized["files"])
        evidence = self.native_evidence()
        self.assertNotIn(secret.decode(), json.dumps(evidence))
        self.assertNotIn("notes", evidence["unstaged"])

    def test_git_omits_hunks_from_sensitive_config_history_but_keeps_clean_changes(self):
        config = ".codex/config.toml"
        clean = ".agents/plugins/marketplace.json"
        header = b"-----BEGIN PRIVATE KEY-----"
        before = header + b"\n" + b"filler line\n" * 12
        self.put(config, before + b"PRIVATE_HISTORY_A\n")
        self.put(clean, b"original\n")
        self.git("add", "--", config, clean)
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "fixture")
        self.put(config, before + b"PRIVATE_HISTORY_B\n")
        self.put(clean, b"CLEAN_STAGED\n")
        self.git("add", "--", config, clean)
        self.put(config, b"safe current configuration\n")
        self.put(clean, b"CLEAN_WORKTREE\n")

        raw = self.git("diff", "--cached", "--", config)
        self.assertIn(b"PRIVATE_HISTORY_B", raw)
        self.assertNotIn(header, raw)
        evidence = self.native_evidence()
        self.assertNotIn("PRIVATE_HISTORY", json.dumps(evidence))
        self.assertNotIn(header.decode(), json.dumps(evidence))
        self.assertIn("+CLEAN_STAGED", evidence["staged"])
        self.assertIn("+CLEAN_WORKTREE", evidence["unstaged"])

    def test_pagination_including_single_long_line(self):
        source = ("x" * 140000 + "\n" + "tail" * 12000).encode()
        line = column = 1
        segments = {1: [], 2: []}
        pages = 0
        while line:
            page = text_page(source, line, column)
            for segment in page["text"].splitlines():
                num, text = segment.split(": ", 1)
                segments[int(num)].append(text)
            line, column = page["next_line"], page["next_column"]
            pages += 1
        self.assertGreater(pages, 4)
        self.assertEqual(source.decode().splitlines(), ["".join(lines) for lines in segments.values()])
        with self.assertRaises(ValueError):
            text_page(b"line", line=17)

    def test_crlf_and_modes_match_host_and_preserve_index(self):
        self.git("config", "core.autocrlf", "true")
        self.git("config", "core.filemode", "false")
        self.put("file", b"a\r\nb\r\n")
        self.git("add", "file")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "fixture")
        self.put("file", b"a\r\nx\r\n")
        status = self.git("status", "--short").decode()
        idx = (self.root / ".git/index").read_bytes()
        self.assertEqual(status, self.native_evidence()["status"])
        self.assertEqual(idx, (self.root / ".git/index").read_bytes())

    def test_prior_proposal_cannot_edit_installed_plugin_or_catalog(self):
        for name in ("plugins/CUE-ANTIGRAVITY/bridge.mts", ".agents/skills/x/SKILL.md",
                     ".claude-plugin/marketplace.json", ".codex/config.toml"):
            store, tid, pid = self.store_proposal(name, None, b"payload")
            with self.assertRaisesRegex(ValueError, "fora do escopo"):
                patch_action(store, self.root, tid, pid, "apply")
            self.assertFalse((self.root / name).exists())
            self.assertEqual("pending", store.status(tid)["proposal"]["state"])

    def test_patch_inspect_one_mib_is_compact_with_full_opt_in(self):
        before = b"x" * (1024 * 1024-2) + b"\na"
        after = before[:-1]+b"b"
        store, tid, pid = self.store_proposal("sample", before, after)
        compact = patch_action(store, self.root, tid, pid, "inspect")
        full = patch_action(store, self.root, tid, pid, "inspect", full=True)
        self.assertLess(len(json.dumps(compact).encode()), 8192)
        self.assertEqual(2, compact["changes"]["sample"]["line"])
        self.assertEqual(["b"], compact["changes"]["sample"]["added_preview"])
        self.assertEqual(after, base64.b64decode(full["changes"]["sample"]["after"][1]))
        self.assertGreater(len(json.dumps(full)), 2700000)

    def test_links_protect_read_materialization_write_and_previous_proposal(self):
        outside = self.root.parent / "external"
        outside.mkdir()
        (outside / "marker").write_bytes(b"outside")
        self.create_directory_link("jump", outside)
        self.create_directory_link(".codex/jump", outside)
        self.create_directory_link("plugins/cue-antigravity/skills/investigar", outside)
        (outside / "SKILL.md").write_bytes(b"outside distribution")
        names = ["jump/marker", ".codex/jump/marker", "plugins/cue-antigravity/skills/investigar/SKILL.md"]
        view = ProjectView(self.root, references=names)
        for name in names:
            self.assertNotIn(name, view.discover())
            self.assertNotIn(name, view.materialize()["files"])
            for op in (view.read, view.verify_write):
                with self.assertRaises(ValueError):
                    op(name)
        store, tid, pid = self.store_proposal("jump/marker", None, b"changed")
        with self.assertRaises(ValueError):
            patch_action(store, self.root, tid, pid, "apply")
        self.assertEqual(b"outside", (outside / "marker").read_bytes())

    def create_directory_link(self, name, outside):
        linked = self.root / name
        linked.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                "New-Item -ItemType Junction -Path $env:CUE_TEST_JUNCTION -Target $env:CUE_TEST_TARGET | Out-Null"],
                env={**os.environ, "CUE_TEST_JUNCTION": str(linked), "CUE_TEST_TARGET": str(outside)}, check=True)
            self.addCleanup(os.rmdir, linked)
        else:
            linked.symlink_to(outside, target_is_directory=True)


if __name__ == "__main__":
    unittest.main()
