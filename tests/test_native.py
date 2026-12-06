import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cue.antigravity import ACPError, Antigravity
from cue.evidence import Evidence
from cue.service import Service
from cue.snapshot import Snapshot
from cue.store import Store
from cue.workspace import WorkspaceChanged


def git(root, *args, env=None):
    native = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "user.name=Cue", "-c", "user.email=cue@example.invalid",
         "-c", "commit.gpgsign=false", *args], cwd=root, check=True, capture_output=True, env=env,
    )
    return native.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NativeSnapshot(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name)
        self.root = self.fixture / "source"
        self.root.mkdir()
        git(self.root, "init", "-q")
        (self.root / "review.txt").write_bytes(b"original\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")

    def test_large_diffs_match_their_source_exactly(self):
        source = self.root / "review.txt"
        marker = b"LAST_LINE"
        source.write_bytes(b"x" + b"\n" + marker + b"\n")
        overhead = len(git(self.root, "diff", "--", "review.txt")) - 1
        for size in (63999, 64000, 64001, 276637, 1_048_623):
            with self.subTest(size=size):
                source.write_bytes(b"x" * (size - overhead) + b"\n" + marker + b"\n")
                expected = git(self.root, "diff", "--", "review.txt")
                self.assertEqual(len(expected), size)
                target = self.fixture / str(size)
                state = Snapshot(self.root, target).prepare()
                self.assertEqual(state.head, state.snapshot_head)
                native = git(target, "diff", "--", "review.txt")
                self.assertEqual((len(native), sha(native), native.endswith(marker + b"\n")),
                                 (size, sha(expected), True))

    def test_head_index_worktree_and_commands_match(self):
        source = self.root / "review.txt"
        (self.root / "deleted.txt").write_text("delete", encoding="utf-8")
        (self.root / "unstaged.txt").write_text("base", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "deletable")
        source.write_text("staged\n", encoding="utf-8")
        git(self.root, "add", "review.txt")
        source.write_text("unstaged ç\n" + "ō" * 5000, encoding="utf-8")
        (self.root / "unstaged.txt").write_text("modified", encoding="utf-8")
        (self.root / "deleted.txt").unlink()
        (self.root / "new.txt").write_text("new", encoding="utf-8")
        (self.root / "intent.txt").write_text("intent", encoding="utf-8")
        git(self.root, "add", "-N", "intent.txt")
        (self.root / ".gitignore").write_text(".agents/\n.codex/\n", encoding="utf-8")
        for directory in (".agents/skills/demo", ".codex/plugins/demo"):
            path = self.root / directory
            path.mkdir(parents=True)
            (path / "README.md").write_text("workspace instructions", encoding="utf-8")
        for number in range(250):
            (self.root / f"part-{number:03}.txt").write_text(f"marker {number}", encoding="utf-8")

        commands = (("rev-parse", "HEAD"), ("status", "--porcelain=v1"), ("diff",),
                    ("diff", "--cached"), ("diff", "--stat"), ("diff", "--name-only"),
                    ("diff", "--", "review.txt"), ("log", "--format=%H"))
        before = [sha(git(self.root, *args)) for args in commands]
        index = sha((self.root / ".git/index").read_bytes())
        target = self.fixture / "authorized"
        snapshot = Snapshot(self.root, target).prepare()
        self.assertEqual(snapshot.head, snapshot.snapshot_head)
        self.assertEqual(before, [sha(git(target, *args)) for args in commands])
        self.assertEqual(index, sha((self.root / ".git/index").read_bytes()))
        self.assertGreater(len(snapshot.files), 250)
        self.assertTrue((target / ".agents/skills/demo/README.md").is_file())
        self.assertTrue((target / ".codex/plugins/demo/README.md").is_file())

    def test_sensitive_history_refs_links_and_exclusions_never_enter_snapshot(self):
        fake_key = "AKIA" + "1" * 16
        archive = self.root / "archived.txt"
        archive.write_text(fake_key, encoding="utf-8")
        (self.root / "private").mkdir()
        (self.root / "private/note").write_text("protected marker", encoding="utf-8")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "historic")
        archive.unlink()
        git(self.root, "add", "-u")
        git(self.root, "commit", "-qm", "deleted")
        (self.root / ".env").write_text("private configuration", encoding="utf-8")
        (self.root / ".gitignore").write_text("ignored.*\n", encoding="utf-8")
        (self.root / "ignored.txt").write_text("eligible explicit reference", encoding="utf-8")
        (self.root / "ignored.bin").write_text("not selected", encoding="utf-8")
        outside = self.fixture / "outside.txt"
        outside.write_text("external", encoding="utf-8")
        if os.name == "posix":
            (self.root / "symlink.txt").symlink_to(outside)
            os.link(outside, self.root / "hardlink.txt")
            git(self.root, "add", "symlink.txt")
        git(self.root, "config", "remote.private.url", "https://private.example.invalid")

        target = self.fixture / "authorized"
        snapshot = Snapshot(self.root, target, ["private"], ["ignored.txt"]).prepare()
        self.assertNotEqual(snapshot.head, snapshot.snapshot_head)
        raw = git(target, "log", "-p", "--all")
        for secret in (fake_key, "protected marker", "private configuration", "external"):
            self.assertNotIn(secret.encode(), raw)
        for path in ("private", ".env", "archived.txt", "ignored.bin", "symlink.txt", "hardlink.txt"):
            self.assertFalse((target / path).exists())
        self.assertTrue((target / "ignored.txt").is_file())
        self.assertNotIn("private.example.invalid", (target / ".git/config").read_text())
        self.assertEqual(b"", git(target, "fsck", "--no-reflogs", "--no-progress"))

    def test_rejects_checkout_modified_during_capture(self):
        target = self.fixture / "authorized"
        snapshot = Snapshot(self.root, target)
        original = snapshot.copy_working

        def concurrent(*args):
            result = original(*args)
            (self.root / "review.txt").write_text("concurrent edit", encoding="utf-8")
            return result

        with patch.object(snapshot, "copy_working", side_effect=concurrent):
            with self.assertRaises(WorkspaceChanged):
                snapshot.prepare()


def frame(**attributes):
    return (json.dumps({"jsonrpc": "2.0", **attributes}, ensure_ascii=False) + "\n").encode("utf-8")


def update(text):
    return frame(method="session/update", params={"sessionId": "fixture", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}})


class WireTest(unittest.IsolatedAsyncioTestCase):
    def peer(self, **options):
        process = Mock()
        process.returncode = 0
        process.stdin.drain = AsyncMock()
        process.stdout = asyncio.StreamReader(limit=1024)
        acp = Antigravity(process, **options)
        acp.session = "fixture"
        return process, acp

    async def test_fragmentation_and_separate_consecutive_error_counter(self):
        events = []
        process, acp = self.peer(diagnostic=events.append)
        buffer = b'{garbage}\n' + update("avaliação ") + b'[]\n' + update("🤖") + b'{oops}\n' + update(" ok")
        buffer += frame(id=40, result={"stopReason": "cancelled"})
        buffer += frame(id=1, result={"stopReason": "end_turn"})
        async def feed():
            for byte in buffer:
                process.stdout.feed_data(bytes([byte]))
                await asyncio.sleep(0)
        feeder = asyncio.create_task(feed())
        self.assertEqual(await acp.turn("objective"), "avaliação 🤖 ok")
        await feeder
        self.assertEqual([event["total_errors"] for event in events], [1, 2, 3])
        self.assertEqual([event["consecutive_errors"] for event in events], [1, 1, 1])
        self.assertEqual(acp.fragment_count, 3)

    async def test_distinguishes_transport_provider_and_response_failures(self):
        cases = (
            (b'x\nx\nx\n', "syntax"), (b'[]\n[]\n[]\n', "structure"), (b'{"jsonrpc":', "incomplete_frame"),
            (b"", "process_exit"), (b"x" * 1025, "frame_limit"),
            (frame(id=1, result={"stopReason": "end_turn"}), "empty"),
            (frame(id=1, error={"code": -32000, "message": "private material"}), "authentication"),
            (frame(id=1, error={"code": 503, "message": "private material"}), "provider_unavailable"),
            (frame(id=1, error={"code": -32603, "message": "context window too small"}), "context_limit"),
        )
        for payload, category in cases:
            with self.subTest(category=category):
                process, acp = self.peer()
                process.stdout.feed_data(payload)
                process.stdout.feed_eof()
                with self.assertRaises(ACPError) as error:
                    await acp.turn("test")
                self.assertEqual(error.exception.category, category)
                self.assertNotIn("private material", str(error.exception))

    async def test_native_permission_does_not_use_always_grants(self):
        process, acp = self.peer(approve=AsyncMock(return_value=True))
        process.stdout.feed_data(frame(id="provider-1", method="session/request_permission", params={
            "sessionId": "fixture", "toolCall": {"kind": "read"},
            "options": [{"optionId": "yes", "kind": "allow_once"}, {"optionId": "forever", "kind": "allow_always"}],
        }) + update("done") + frame(id=1, result={"stopReason": "end_turn"}))
        self.assertEqual(await acp.turn("check"), "done")
        reply = json.loads(process.stdin.write.call_args_list[-1].args[0])
        self.assertEqual(reply["result"]["outcome"], {"outcome": "selected", "optionId": "yes"})

    async def test_idle_and_partial_stop(self):
        process, acp = self.peer()
        with patch("cue.antigravity.IDLE_TIMEOUT", 0.01):
            with self.assertRaises(ACPError) as error:
                await acp.turn("idle")
        self.assertEqual(error.exception.category, "idle_timeout")
        process, acp = self.peer()
        process.stdout.feed_data(update("partial evidence") + frame(id=1, result={"stopReason": "max_tokens"}))
        self.assertEqual(await acp.turn("bounded"), "partial evidence")
        self.assertEqual(acp.stop, "max_tokens")

    async def test_reports_and_events_are_paged_without_slicing_the_stored_report(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(":memory:", "fixture")
            self.addCleanup(store.db.close)
            service = Service(store, Path(directory), Mock())
            task = store.submit({"key": "pages", "goal": "read", "expected": "paper", "scope": "investigate"})["task"]
            for index in range(210):
                store.event(task, {"action": "diagnostic", "number": index})
            store.finish(task, "partial", {"report": "🙂" * 100_000, "reason": "provider_max_tokens"})
            status = await service.dispatch("await_result", {"task": task})
            self.assertEqual((status["state"], len(status["report"])), ("partial", 6000))
            page = await service.dispatch("result", {"task": task, "report_offset": 16384, "report_limit": 20000})
            self.assertEqual((page["result"]["report_total_chars"], page["result"]["report_next_offset"]),
                             (100000, 36384))
            events = await service.dispatch("wait", {"task": task, "seconds": 0})
            self.assertEqual((len(events["events"]), events["next_cursor"]), (100, 100))


class EvidenceTest(unittest.TestCase):
    def test_listing_git_and_reads_are_distinct_and_sensitive_outputs_are_omitted(self):
        result, events = {}, []
        evidence = Evidence(result, lambda p: p in ("listed", "opened"), events.append)
        for identifier, kind, name, args in (
            ("list", "read", "list_directory", {"path": "/project/listed"}),
            ("read", "read", "read_file", {"AbsolutePath": "/project/opened"}),
            ("git", "execute", "run_command", {"CommandLine": "git diff --cached"}),
        ):
            evidence({"sessionUpdate": "tool_call", "toolCallId": identifier, "status": "pending",
                      "kind": kind, "name": name, "rawInput": args, "rawOutput": "PRIVATE_MARKER"})
            evidence({"sessionUpdate": "tool_call_update", "toolCallId": identifier, "status": "completed"})
        self.assertEqual((result["opened"], result["list_targets"], result["git_operations"]),
                         (["opened"], ["listed"], ["diff"]))
        self.assertNotIn("PRIVATE_MARKER", json.dumps(events))
