import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cue import runtime
from cue.legacy_cleanup import record_preferences
from cue.store import Store
from setup_cue import identity


class PersonalAdoption(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.root = self.folder / "checkout"
        self.root.mkdir()
        self.project = identity(self.root)
        self.source = self.folder / "legacy.sqlite"
        self.dest = self.folder / "personal.sqlite"
        self.legacy = self.store(self.source)
        self.personal = self.store(self.dest)
        self.task = self.legacy.submit(dict(key="old", goal="fixture", scope="propose", expected="brief"))["task"]
        self.legacy.claim()
        self.legacy.finish(self.task, "completed", {"report": "old report"},
                           {"delta": {}, "index": {}, "base": "fixture"})
        self.legacy.db.execute("UPDATE tasks SET cleanup='clean'")
        self.legacy.db.execute("INSERT INTO approvals VALUES ('approval',?,'signed operation','allow')", (self.task,))

    def store(self, path):
        store = Store(str(path), self.project)
        self.addCleanup(store.db.close)
        return store

    def run_import(self, expected=0):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", runtime._IMPORT_STATE,
             self.project, str(self.source), str(self.dest)],
            cwd=Path(runtime.__file__).resolve().parents[1], capture_output=True)
        self.assertEqual(expected, result.returncode, result.stderr.decode("utf8", errors="replace"))
        return result.stderr.decode("utf8", errors="replace")

    def test_empty_db_opened_by_info_adopts_wal_and_preserves_later_work(self):
        self.assertTrue(Path(str(self.source) + "-wal").is_file())
        self.assertTrue(Path(str(self.dest) + "-wal").is_file())
        self.legacy.db.execute("PRAGMA user_version=8")
        self.personal.db.execute("BEGIN")
        self.assertEqual(0, self.personal.db.execute("SELECT count(*) FROM tasks").fetchone()[0])
        self.run_import()
        # The existing connection sees the new committed state after its previous read ends.
        self.personal.db.commit()
        self.assertEqual(8, self.personal.db.execute("PRAGMA user_version").fetchone()[0])
        for table in ("binding", "tasks", "events", "proposals", "approvals"):
            query = f"SELECT * FROM {table} ORDER BY rowid"
            self.assertEqual(self.legacy.db.execute(query).fetchall(), self.personal.db.execute(query).fetchall())
        added = self.personal.submit(dict(key="new", scope="investigate", expected="brief", goal="new"))["task"]
        self.personal.db.execute("UPDATE proposals SET state='applied' WHERE task=?", (self.task,))
        self.run_import()
        self.assertEqual("queued", self.personal.row(added)["state"])
        self.assertEqual("applied", self.personal.status(self.task)["proposal"]["state"])
        self.assertEqual("pending", self.legacy.status(self.task)["proposal"]["state"])
        self.personal.db.execute("UPDATE tasks SET result='different' WHERE id=?", (self.task,))
        self.assertIn("outro histórico", self.run_import(expected=1))
        self.assertEqual("different", self.personal.row(self.task)["result"])

    def test_no_tasks_does_not_mean_empty_if_audit_data_or_custom_metadata_exists(self):
        self.personal.db.execute("INSERT INTO events(task,detail) VALUES ('local','receipt')")
        self.assertIn("outro histórico", self.run_import(expected=1))
        self.assertEqual("receipt", self.personal.db.execute("SELECT detail FROM events").fetchone()[0])
        self.personal.db.execute("DELETE FROM events")
        self.personal.db.execute("PRAGMA application_id=123")
        self.assertIn("Metadados divergentes", self.run_import(expected=1))
        self.assertEqual(123, self.personal.db.execute("PRAGMA application_id").fetchone()[0])
        self.personal.db.execute("PRAGMA application_id=0")
        self.personal.db.execute("CREATE TABLE local_notes(note TEXT)")
        self.assertIn("Esquema divergente", self.run_import(expected=1))
        self.assertEqual(0, self.personal.db.execute("SELECT count(*) FROM tasks").fetchone()[0])

    def test_configure_merges_latest_legacy_record_after_test_discovery(self):
        profile = self.folder / "profile"
        profile.mkdir()
        (self.root / ".git").mkdir()
        args = SimpleNamespace(test_json='["python","-V"]', container=None, directory=None, exclude_path=[],
                               slots=None, signer=None, network=None)
        def discover(root):
            record_preferences(profile, root, self.project,
                               {"project": self.project, "target": {"source": str(root)}, "slots": 3})
            return [{"source": str(root), "container": "example", "directory": "/work", "image": "test"}]

        with patch("setup_cue.targets", side_effect=discover), \
             patch("cue.runtime.docker", return_value=json.dumps([{"Config": {}}])):
            runtime.configure_checkout(profile, self.root, args)
        data = runtime.preferences(profile, self.root)
        self.assertEqual(self.project, data["legacy_state"])
        self.assertEqual(3, data["slots"])
        self.assertEqual(["python", "-V"], data["test"])
        self.assertEqual("example", data["target"]["container"])
