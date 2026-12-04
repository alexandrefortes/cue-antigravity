import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from cue import personal
from cue.installation import formatted


@unittest.skipUnless(shutil.which("codex"), "Requires the installed Codex CLI")
class PersonalMarketplace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.profile = home / "profile"
        self.profile.mkdir()
        # Windows cannot restore inherited empty variables with os.putenv().
        # Give the installer and its child processes a separate environment.
        self.env = {**os.environ,
            "CODEX_HOME": str(self.profile), "HOME": str(home), "USERPROFILE": str(home),
            "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never",
        }
        self.enterContext(patch.object(personal.os, "environ", self.env))
        self.market = self.profile / "cue/marketplace"
        self.catalog = self.market / ".agents/plugins/marketplace.json"
        self.package = self.market / personal.SOURCE_PATH
        self.config = self.profile / "config.toml"
        self.config.write_text('# Keep this comment\n[plugins."neighbor@other"]\nenabled = false\n'
                               '[plugins."cue-antigravity@cue-personal".mcp_servers.cue.tools.list]\n'
                               'approval_mode = "approve"\n', encoding="utf8")
        self.checkout = home / "checkout"
        self.checkout.mkdir()
        subprocess.run(["git", "init", "-q", str(self.checkout)], env=self.env, check=True)
        self.sources = home / "release"
        shutil.copytree(personal.ROOT / "plugin", self.sources / "plugin")
        shutil.copyfile(personal.ROOT / "setup_cue.py", self.sources / "setup_cue.py")
        (self.sources / "cue").mkdir()
        for path in (personal.ROOT / "cue").glob("*.py"):
            shutil.copyfile(path, self.sources / "cue" / path.name)

    def release(self, version):
        manifest = self.sources / "plugin/plugin.json"
        body = json.loads(manifest.read_bytes())
        body["version"] = version
        manifest.write_bytes(formatted(body))

    def install(self):
        return personal.install_personal(source=self.sources)

    @unittest.skipUnless(os.name == "nt", "Windows holds the working directory open for the process")
    def test_upgrade_while_a_chat_uses_the_old_cache(self):
        self.release("0.4.0")
        self.install()
        cache = self.profile / "plugins/cache" / personal.MARKET / personal.PACKAGE
        old, new = cache / "0.4.0", cache / "0.4.1"
        relative = Path("skills/investigar/SKILL.md")
        original = (old / relative).read_bytes()
        prefs = self.profile / "cue/projects/fixture.json"
        prefs.parent.mkdir()
        prefs.write_bytes(b'{"user_setting":true}\n')
        # Like the Desktop's stdio MCP, this child keeps its cache cwd for the whole chat.
        child = ["import sys", "from pathlib import Path", "print(Path.cwd(), flush=True)",
                 "sys.stdin.readline()", "print(Path.cwd(), flush=True)"]
        with subprocess.Popen([sys.executable, "-B", "-c", "\n".join(child)], cwd=old, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8") as chat:
            try:
                self.assertEqual(old, Path(chat.stdout.readline().strip()).resolve())
                changed = original + b"\nFixture release update.\n"
                (self.sources / "plugin" / relative).write_bytes(changed)
                self.release("0.4.1")
                self.install()
                found = json.loads(subprocess.run(
                    ["codex", "plugin", "list", "--marketplace", personal.MARKET, "--json"],
                    cwd=self.checkout, env=self.env, capture_output=True, check=True).stdout)["installed"]
                self.assertEqual([(personal.PLUGIN_ID, "0.4.1", True)],
                                 [(p["pluginId"], p["version"], p["enabled"]) for p in found])
                self.assertEqual(changed, (new / relative).read_bytes())
                observed = [self.config, self.catalog, self.package / relative, new / relative, prefs]
                before = [p.stat().st_mtime_ns for p in observed]
                self.install()
                self.assertEqual(before, [p.stat().st_mtime_ns for p in observed])
                self.assertEqual(b'{"user_setting":true}\n', prefs.read_bytes())
                self.assertIsNone(chat.poll())
            finally:
                stdout, _ = chat.communicate("\n", timeout=10)
            self.assertEqual(0, chat.returncode)
            self.assertEqual(old, Path(stdout.strip()).resolve())

        unknown = old / "local-note.txt"
        unknown.write_text("personal file", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "local-note.txt"):
            personal.uninstall_personal()
        self.assertEqual("personal file", unknown.read_text(encoding="utf8"))
        unknown.unlink()
        previous = old / relative
        previous.parent.mkdir(parents=True, exist_ok=True)
        previous.write_bytes(b"personal edit")
        with self.assertRaisesRegex(ValueError, "SKILL.md"):
            personal.uninstall_personal()
        self.assertEqual(b"personal edit", previous.read_bytes())
        previous.write_bytes(original)
        (new / relative).unlink()
        with self.assertRaisesRegex(ValueError, "SKILL.md"):
            personal.uninstall_personal()
        (new / relative).write_bytes(changed)
        self.assertEqual([], personal.uninstall_personal())
        self.assertEqual([], personal.uninstall_personal())
        self.assertEqual(b'{"user_setting":true}\n', prefs.read_bytes())

    def test_cli_shared_source_upgrade_recovery_and_neutral_checkout(self):
        self.release("0.4.0")
        sibling = {"name": "neighbor", "source": {"source": "local", "path": "./plugins/neighbor"}}
        meta = {"name": personal.MARKET, "label": "My collection", "plugins": [sibling]}
        self.catalog.parent.mkdir(parents=True)
        self.catalog.write_bytes(formatted(meta))
        self.assertEqual(self.catalog, self.install())
        cache = self.profile / "plugins/cache" / personal.MARKET / personal.PACKAGE
        first = cache / "0.4.0"
        self.assertEqual(personal.PACKAGE, json.loads((first / "plugin.json").read_bytes())["name"])
        self.assertFalse((first / "binding.json").exists())
        self.assertEqual(json.loads((first / "runtime/host.json").read_bytes()),
                         {"python": sys.executable, "profile": str(self.profile.resolve())})
        self.assertEqual((self.sources / "setup_cue.py").read_bytes(), (first / "runtime/setup_cue.py").read_bytes())
        for path in (self.sources / "cue").glob("*.py"):
            self.assertEqual(path.read_bytes(), (first / "runtime/cue" / path.name).read_bytes())
        observed = [self.catalog, self.config, self.package / "bridge.mts", first / "bridge.mts"]
        before = [path.stat().st_mtime_ns for path in observed]
        self.install()
        self.assertEqual(before, [path.stat().st_mtime_ns for path in observed])
        self.release("0.4.1")
        with patch.object(personal, "_discard_backup", side_effect=RuntimeError("simulated interruption")):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.install()
        self.install()
        found = json.loads(subprocess.run(
            ["codex", "plugin", "list", "--marketplace", personal.MARKET, "--json"], cwd=self.checkout,
            env=self.env, capture_output=True, check=True).stdout)["installed"]
        self.assertEqual([(personal.PLUGIN_ID, "0.4.1", True)], [(p["pluginId"], p["version"], p["enabled"]) for p in found])
        self.assertEqual(self.package, Path(found[0]["source"]["path"]).resolve())
        self.assertFalse((self.checkout / ".agents").exists())
        self.assertFalse((self.checkout / ".codex").exists())

        extra = self.package / "personal-notes.md"
        extra.write_text("Keep this file")
        prefs = self.profile / "cue/test-preference"
        prefs.write_text("Keep this setting")
        self.assertEqual([self.package], personal.uninstall_personal())
        self.assertEqual([], personal.uninstall_personal())
        self.assertEqual("Keep this file", extra.read_text())
        self.assertEqual("Keep this setting", prefs.read_text())
        self.assertFalse((self.package / "bridge.mts").exists())
        self.assertEqual(meta, json.loads(self.catalog.read_bytes()))
        config = tomllib.loads(self.config.read_text(encoding="utf8"))
        self.assertFalse(config["plugins"]["neighbor@other"]["enabled"])
        self.assertEqual({"mcp_servers": {"cue": {"tools": {"list": {"approval_mode": "approve"}}}}},
                         config["plugins"][personal.PLUGIN_ID])
        self.assertIn(personal.MARKET, config["marketplaces"])
        self.assertFalse((cache / "0.4.1/plugin.json").exists())

    def test_empty_personal_market_is_removed_and_occupied_source_is_preserved(self):
        self.release("0.4.0")
        self.package.mkdir(parents=True)
        marker = self.package / "foreign"
        marker.write_text("other source")
        with self.assertRaisesRegex(ValueError, "ocupado"):
            self.install()
        self.assertEqual("other source", marker.read_text())
        marker.unlink()
        self.package.rmdir()
        self.install()
        original = self.package / "bridge.mts"
        original.write_text("local edit")
        self.release("0.4.1")
        with self.assertRaisesRegex(ValueError, "bridge.mts"):
            self.install()
        self.assertEqual("local edit", original.read_text())
        self.assertEqual([self.package], personal.uninstall_personal())
        self.assertEqual("local edit", original.read_text())
        self.assertFalse(self.catalog.exists())
        self.assertNotIn(personal.MARKET, tomllib.loads(self.config.read_text()).get("marketplaces", {}))
