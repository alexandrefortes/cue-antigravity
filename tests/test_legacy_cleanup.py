import json
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from cue import installation as package
from cue.legacy_cleanup import cleanup_legacy, inventory_legacy, record_preferences, remove_sections
from setup_cue import identity


class LegacyCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.repo = base / "checkout"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.project = identity(self.repo)
        self.config = self.home / "config.toml"

    def cache(self, b, version="0.1.0", contents=None):
        tree = self.home / "plugins/cache" / b["marketplace"] / b["package"] / version
        tree.mkdir(parents=True)
        if contents:
            shutil.copytree(contents, tree, dirs_exist_ok=True)
        else:
            (tree / "binding.json").write_bytes(json.dumps(b).encode())
            (tree / "plugin.json").write_text(json.dumps({"name": b["package"], "version": version}))
            (tree / "bridge.mts").write_text("test legacy package")
        return tree

    def test_current_checkout_shared_market_personal_config_and_git(self):
        root, home = self.repo, self.home
        catalog = root / package.CATALOGS[0]
        catalog.parent.mkdir(parents=True)
        neighbor = {"name": "pstack", "source": {"source": "local", "path": "./plugins/pstack"}}
        catalog.write_text(json.dumps({"name": "shared", "plugins": [neighbor], "owner": "local"}))
        subprocess.run(["git", "-C", str(root), "add", "--", package.CATALOGS[0]], check=True)
        index = (root / ".git/index").read_bytes()
        package.install_package(root, self.project)
        tree = root / package.PACKAGE
        b = json.loads((tree / "binding.json").read_bytes())
        version = json.loads((tree / "plugin.json").read_bytes())["version"]
        cached = self.cache(b, version, tree)
        (tree / "bridge.mts").write_text("user customization")
        (tree / "note.md").write_text("user note")
        key = b["package"] + "@" + b["marketplace"]
        self.config.write_text(f'[projects.{json.dumps(str(root))}]\ntrust_level="trusted"\n'
                               f'[marketplaces.shared]\nsource_type="local"\nsource={json.dumps(str(root))}\n'
                               f'[plugins.{json.dumps(key)}]\nenabled=false\n'
                               '[plugins."pstack@shared"]\nenabled=true\n[plugins."cue@personal"]\nenabled=true\n')
        readout = inventory_legacy(home, engine=False)
        self.assertEqual([str(root)], [p["root"] for p in readout["projects"]])
        other = home / "another"
        other.mkdir()
        self.assertEqual([], cleanup_legacy(home, [other], engine=False))
        report, = cleanup_legacy(home, engine=False)
        self.assertEqual({str(tree / "note.md"), str(tree / "bridge.mts")}, set(report["preserved"]))
        self.assertEqual("user customization", (tree / "bridge.mts").read_text())
        self.assertFalse(cached.exists())
        self.assertEqual(index, (root / ".git/index").read_bytes())
        self.assertEqual({"name": "shared", "plugins": [neighbor], "owner": "local"}, json.loads(catalog.read_bytes()))
        config = tomllib.loads(self.config.read_text())
        self.assertEqual({"pstack@shared", "cue@personal"}, set(config["plugins"]))
        self.assertIn("shared", config["marketplaces"])
        self.assertFalse((root / ".git/cue-antigravity").exists())
        self.assertEqual([], cleanup_legacy(home, engine=False))

    def test_obsolete_versions_archived_by_content_before_retirement(self):
        own = "cue-" + self.project
        b = package.binding(self.repo, self.project, own)
        cache = self.cache(b)
        src = self.repo / package.LEGACY
        shutil.copytree(cache, src)
        (cache / "unknown.txt").write_bytes(b"untouched")
        self.config.write_text(f'[marketplaces.{json.dumps(own)}]\nsource_type="local"\nsource={json.dumps(str(self.repo))}\n'
                               f'[plugins.{json.dumps("cue@" + own)}]\nenabled=true\n')
        catalog = self.repo / package.CATALOGS[1]
        catalog.parent.mkdir()
        catalog.write_text(json.dumps({"name": own, "plugins": [{"name":"cue", "source":{"source":"local","path":"./.cue-plugin"}}]}))
        report, = cleanup_legacy(self.home, engine=False)
        archived = {(Path(p["original"]).parent, Path(p["original"]).name): Path(p["backup"]).read_bytes()
                    for p in report["backups"]}
        self.assertEqual(b"test legacy package", archived[(src, "bridge.mts")])
        self.assertEqual(b"test legacy package", archived[(cache, "bridge.mts")])
        self.assertFalse(src.exists())
        self.assertEqual(["unknown.txt"], [p.name for p in cache.iterdir()])
        self.assertFalse(catalog.exists())
        self.assertNotIn(own, self.config.read_text())
        self.assertEqual([], cleanup_legacy(self.home, engine=False))

    def test_strip_exact_tables_preserves_native_config_and_multiline_text(self):
        key = "cue@cue-" + self.project
        prefix = f'text = """\r\n[plugins."{key}"]\r\n"""\r\n'
        raw = (prefix + f'[plugins."{key}"]\r\nenabled=false\r\n[plugins."{key}".policy]\r\nsetting=42\r\n'
               + '# neighbor\r\n[plugins."pstack@market"]\r\nenabled = true\r\n').encode()
        result = remove_sections(raw, "plugins", [key])
        self.assertEqual({"pstack@market": {"enabled": True}}, tomllib.loads(result.decode())["plugins"])
        self.assertTrue(result.startswith(prefix.encode()))
        self.assertIn(b'# neighbor\r\n', result)

    def test_desktop_database_discovers_checkout_without_trust_or_cache_record(self):
        b = package.binding(self.repo, self.project, "local-market")
        old = self.repo / package.LEGACY
        old.mkdir()
        (old / "binding.json").write_bytes(json.dumps(b).encode())
        db = sqlite3.connect(self.home / "state_5.sqlite")
        db.execute("CREATE TABLE project_roots(path TEXT)")
        db.execute("INSERT INTO project_roots VALUES (?)", (str(self.repo),))
        db.commit()
        db.close()
        inv = inventory_legacy(self.home, engine=False)
        self.assertEqual([str(self.repo)], [p["root"] for p in inv["projects"]])
        self.assertEqual([], inv["unreadable_registries"])

    def test_stopped_service_with_pending_cleanup_keeps_its_installation(self):
        package.install_package(self.repo, self.project)
        catalog = self.repo / package.CATALOGS[0]
        original = catalog.read_bytes()
        info = {"Id":"legacy", "Name":"/legacy", "State":{"Running":False}}
        cfg = {"project":self.project, "target":{"source":str(self.repo)}}
        resource = {"id":"legacy", "project":self.project, "role":"service", "root":str(self.repo)}
        with (patch("cue.legacy_cleanup.docker_records", return_value=([resource], {})),
              patch("setup_cue.verify_service", return_value=(info, cfg)),
              patch("setup_cue.stop_idle", side_effect=ValueError("limpeza pendente")) as check,
              patch("setup_cue.docker") as docker):
            with self.assertRaisesRegex(ValueError, "limpeza pendente"):
                cleanup_legacy(self.home, [self.repo])
        check.assert_called_once_with(info, self.project)
        docker.assert_not_called()
        self.assertEqual(original, catalog.read_bytes())
        self.assertTrue((self.repo / package.PACKAGE / "binding.json").exists())

    def test_personal_services_excluded_and_state_preferences_keep_existing_data(self):
        from cue.legacy_cleanup import docker_records
        other = {"Id":"cid", "Config":{"Labels":{"io.cue.installation":"personal"}}, "Mounts":[]}
        helper = {"Id":"helper", "Name":"/temporary", "Config":{"Labels":{
            "io.cue.project":self.project, "io.cue.role":"temporary"}}, "Mounts":[], "State":{"Running":True}}
        volumes = [{"Name":f"cue-{self.project}-{role}", "Driver":"local", "Scope":"local",
                    "Labels":{"io.cue.project":self.project, "io.cue.role":role,
                              **({"io.cue.installation":"personal"} if role == "profile" else {})}}
                   for role in ("state", "profile")]
        with patch("setup_cue.docker", side_effect=["cid helper", json.dumps([other, helper]), "v1 v2", json.dumps(volumes)]):
            containers, known = docker_records()
        self.assertEqual([], containers)
        self.assertEqual([f"cue-{self.project}-state"], known[self.project])
        cfg = {"project":self.project, "target":{"source":str(self.repo), "container":"fixture"},
               "excluded_paths":["archive.bin"], "test":["python","-V"], "slots":2}
        record_preferences(self.home, self.repo, self.project, cfg)
        dest = self.home / "cue/projects" / (self.project+".json")
        first = dest.read_bytes()
        self.assertEqual({**{k:v for k,v in cfg.items() if k != "project"},
                          "root":str(self.repo), "legacy_state":self.project}, json.loads(first))
        record_preferences(self.home, self.repo, self.project, cfg)
        self.assertEqual(first, dest.read_bytes())
        with self.assertRaisesRegex(ValueError, "divergem"):
            record_preferences(self.home, self.repo, self.project, {**cfg, "test":["pytest"]})
