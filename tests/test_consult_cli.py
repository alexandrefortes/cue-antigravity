import contextlib
import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/cue-antigravity/scripts/consult.py"
COMPLETE = "[CUE_REVIEW_COMPLETE]\nParecer"


class ConsultTest(unittest.TestCase):
    def invoke(self, *options, reply=None, stdout_bytes=None, notice=b"", returncode=0,
               side_effect=None, stderr_encoding="utf-8"):
        if reply is None:
            reply = {"conversation_id": "cue-test", "response": "Parecer", "status": "SUCCESS"}
        stdout_bytes = json.dumps(reply).encode() if stdout_bytes is None else stdout_bytes
        result = subprocess.CompletedProcess([], returncode, stdout_bytes, notice)
        main = runpy.run_path(str(SCRIPT))["main"]
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        stderr = io.TextIOWrapper(io.BytesIO(), encoding=stderr_encoding)
        with (
            patch.object(sys, "argv", [str(SCRIPT), *options, "Revise a mudança"]),
            patch("shutil.which", return_value="agy"),
            patch("subprocess.run", return_value=result, side_effect=side_effect) as run,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                code = main()
            except SystemExit as exc:
                code = exc.code
            stdout.flush()
            stderr.flush()
            output = stdout.buffer.getvalue().decode()
            diagnostic = stderr.buffer.getvalue().decode()
        return code, output, diagnostic, run.call_args.args[0] if run.called else None

    def test_review_uses_same_commands_in_permissions_and_prompt(self):
        reply = {"conversation_id": "cue-test", "response": COMPLETE, "status": "SUCCESS"}
        code, output, _, command = self.invoke(
            "--review", "--path", "docs/guia café.md", "--path", "src",
            "--conversation", "cue-test", reply=reply,
        )
        self.assertEqual(code, 0)
        self.assertNotIn("--mode", command)
        self.assertEqual(command[command.index("--conversation") + 1], "cue-test")
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertEqual(settings["agentMode"], "")
        self.assertEqual(settings["toolPermission"], "request-review")
        permissions = settings["permissions"]
        self.assertIn("write_file(*)", permissions["deny"])
        allowed_commands = [rule.removeprefix("command(").removesuffix(")") for rule in permissions["allow"]]
        self.assertEqual(len(allowed_commands), 5)
        for item in allowed_commands:
            self.assertTrue(item.startswith("git "))
            self.assertTrue(item.endswith(' -- "docs/guia café.md" "src"'))
        prompt = command[command.index("-p") + 1]
        self.assertEqual([line for line in prompt.splitlines() if line.startswith("git ")], allowed_commands)
        self.assertNotIn("partial", json.loads(output))
        self.assertNotIn("verification_unconfirmed", json.loads(output))

    def test_ordinary_consultation_can_use_another_model_without_review_permissions(self):
        code, output, _, command = self.invoke("--model", "gemini-4-carbon-medium")
        self.assertEqual(code, 0)
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-carbon-medium")
        self.assertNotIn("--settings", command)
        self.assertEqual(json.loads(output), {"conversation_id": "cue-test", "response": "Parecer"})

    def test_incidental_denial_preserves_diagnostic_without_marking_review_partial(self):
        message = b'jetski: a tool required the "command" permission and was auto-denied.\n'
        reply = {"conversation_id": "cue-test", "response": COMPLETE, "status": "SUCCESS"}
        code, output, diagnostic, _ = self.invoke("--review", reply=reply, notice=message)
        self.assertEqual(code, 0)
        self.assertEqual(diagnostic, message.decode())
        self.assertEqual(json.loads(output), {"conversation_id": "cue-test", "response": COMPLETE})

    def test_review_accepts_partial_marker_even_without_cli_diagnostic(self):
        response = "\n**[CUE_REVIEW_PARTIAL]**\nNão pude consultar os arquivos novos."
        reply = {"conversation_id": "cue-test", "response": response, "status": "SUCCESS"}
        code, output, diagnostic, _ = self.invoke("--review", reply=reply)
        self.assertEqual(code, 0)
        self.assertEqual(diagnostic, "")
        self.assertEqual(json.loads(output), {
            "conversation_id": "cue-test", "response": response, "partial": True,
        })

    def test_review_without_marker_preserves_answer_but_verification_is_unconfirmed(self):
        code, output, _, _ = self.invoke("--review")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), {
            "conversation_id": "cue-test", "response": "Parecer", "verification_unconfirmed": True,
        })

    def test_empty_and_canceled_responses_fail_and_keep_conversation_id(self):
        for response, status in (("", "SUCCESS"), (" \n", "SUCCESS"), ("Parcial", "CANCELED")):
            with self.subTest(response=response, status=status):
                reply = {"conversation_id": "cue-test", "response": response, "status": status}
                code, output, diagnostic, _ = self.invoke("--review", reply=reply)
                self.assertEqual(code, 1)
                self.assertIn("cue-test", diagnostic)
                self.assertEqual(output, "")

    def test_provider_error_without_conversation_preserves_reason_and_exit_code(self):
        reply = {"conversation_id": "", "status": "ERROR", "error": "Modelo não encontrado"}
        for returncode in (0, 3):
            with self.subTest(returncode=returncode):
                code, output, diagnostic, _ = self.invoke(reply=reply, returncode=returncode)
                self.assertEqual(code, returncode or 1)
                self.assertEqual(output, "")
                self.assertIn("Modelo não encontrado", diagnostic)
                self.assertNotIn("Falta o ID", diagnostic)

    def test_invalid_json_displays_bounded_provider_output(self):
        child_output = b"Falha da CLI: " + b"x" * 2048 + b"NAO_MOSTRAR"
        code, output, diagnostic, _ = self.invoke(stdout_bytes=child_output, returncode=2)
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertTrue(diagnostic.endswith(child_output[:2048].decode() + "\n"))
        self.assertNotIn("NAO_MOSTRAR", diagnostic)

    def test_timeout_retains_conversation_when_provider_has_output(self):
        reply = {"conversation_id": "cue-test", "status": "ERROR", "error": "print timeout"}
        timeout = subprocess.TimeoutExpired([], 930, output=json.dumps(reply).encode(), stderr=b"Aviso")
        code, output, diagnostic, _ = self.invoke(side_effect=timeout)
        self.assertEqual(code, 124)
        self.assertEqual(output, "")
        self.assertIn("930 segundos", diagnostic)
        self.assertIn("print timeout", diagnostic)
        self.assertIn("cue-test", diagnostic)
        self.assertIn("Aviso\n", diagnostic)

    def test_invalid_scope_stops_before_asking_agy(self):
        for options in (("--path", "."), ("--review", "--target", "HEAD"),
                        ("--review", "--path", "../outside"), ("--review", "--path", "C:/outside"),
                        ("--review", "--path", "with%expansion")):
            with self.subTest(options=options):
                code, output, _, command = self.invoke(*options)
                self.assertEqual(code, 2)
                self.assertEqual(output, "")
                self.assertIsNone(command)

    def test_argument_error_is_utf8_even_if_the_host_uses_a_legacy_encoding(self):
        code, output, diagnostic, command = self.invoke(
            "--review", "--path", "C:/guia café.md", stderr_encoding="cp1252"
        )
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("Caminho de revisão inválido", diagnostic)
        self.assertIn("café", diagnostic)
        self.assertIsNone(command)

    def test_invalid_ref_preserves_the_git_diagnostic(self):
        code, output, diagnostic, command = self.invoke(
            "--review", "--base", "HEAD", returncode=128, stdout_bytes=b"", notice=b"fatal: erro do Git"
        )
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("fatal: erro do Git", diagnostic)
        self.assertEqual(command[0], "git")

    def test_ref_timeout_preserves_git_warning(self):
        warning = b"warning: aviso do Git antes do timeout"
        timeout = subprocess.TimeoutExpired(["git", "rev-parse"], 15, stderr=warning)
        code, output, diagnostic, command = self.invoke("--review", "--base", "HEAD", side_effect=timeout)

        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertEqual(command[0], "git")
        self.assertIn(warning.decode() + "\n", diagnostic)
        self.assertIn("timed out", diagnostic)

    def test_successful_ref_resolution_keeps_warning_outside_review_json(self):
        warning = b"warning: refname 'base' is ambiguous.\n"
        reply = {"conversation_id": "cue-test", "response": COMPLETE, "status": "SUCCESS"}
        processes = [
            subprocess.CompletedProcess([], 0, b"a" * 40 + b"\n", warning),
            subprocess.CompletedProcess([], 0, b"b" * 40 + b"\n", b""),
            subprocess.CompletedProcess([], 0, json.dumps(reply).encode(), b""),
        ]
        code, output, diagnostic, command = self.invoke("--review", "--base", "base", side_effect=processes)

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), {"conversation_id": "cue-test", "response": COMPLETE})
        self.assertEqual(diagnostic, warning.decode())
        self.assertEqual(command[0], "agy")


@unittest.skipUnless(shutil.which("git"), "Git necessário para os testes de escopo")
class GitReviewTest(unittest.TestCase):
    def setUp(self):
        temp_root = Path(tempfile.gettempdir()).resolve()
        temporary = tempfile.TemporaryDirectory(prefix="cue-scope-", dir=temp_root)
        self.root = Path(temporary.name).resolve()
        self.assertEqual(self.root.parent, temp_root)
        self.assertTrue(self.root.name.startswith("cue-scope-"))
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.git("init", "-q", "--template=")
        self.commands = runpy.run_path(str(SCRIPT))["review_commands"]

    def git(self, *args):
        result = subprocess.run(["git", *args], check=True, capture_output=True, encoding="utf-8")
        return result.stdout

    def test_local_scope_in_repository_without_head(self):
        name = "guia café.md"
        tracked = self.root / name
        tracked.write_text("staged_cue\n", encoding="utf-8")
        self.git("add", "--", name)
        tracked.write_text("unstaged_cue\n", encoding="utf-8")
        (self.root / "guia frio.md").write_text("outside_scope\n", encoding="utf-8")
        commands = self.commands([name], None, None, None)
        status, unstaged_stat, staged_stat, unstaged, staged = (
            self.git(*shlex.split(command)[1:]) for command in commands
        )
        self.assertIn("AM", status)
        self.assertNotIn("frio", status)
        self.assertTrue(unstaged_stat and staged_stat)
        self.assertIn("+unstaged_cue", unstaged)
        self.assertIn("+staged_cue", staged)

    def test_comparison_resolves_refs_and_limits_diff_to_paths(self):
        tracked = self.root / "file.txt"
        tracked.write_text("base_marker\n", encoding="utf-8")
        self.commit()
        self.git("tag", "base-marker")
        tracked.write_text("target_marker\n", encoding="utf-8")
        (self.root / "outside.txt").write_text("outside_marker\n", encoding="utf-8")
        self.commit()
        tracked.write_text("working_tree_marker\n", encoding="utf-8")

        commands = self.commands(["file.txt"], "base-marker", None, None)
        self.assertEqual(len(commands), 2)
        self.assertIn(self.git("rev-parse", "base-marker").strip(), commands[1])
        self.assertIn(self.git("rev-parse", "HEAD").strip(), commands[1])
        diff = self.git(*shlex.split(commands[1])[1:])
        self.assertIn("+target_marker", diff)
        self.assertNotIn("working_tree_marker", diff)
        self.assertNotIn("outside_marker", diff)
        reverse = self.commands(["file.txt"], "HEAD", "base-marker", None)
        self.assertIn("+base_marker", self.git(*shlex.split(reverse[1])[1:]))
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stderr(stderr), self.assertRaisesRegex(ValueError, "Referência Git local inválida"):
            self.commands([], "invalid-ref", None, None)

    def commit(self):
        self.git("add", "--", ".")
        self.git("-c", "user.name=Cue Test", "-c", "user.email=cue@example.test",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.git/no-hooks",
                 "commit", "-qm", "Fixture")


if __name__ == "__main__":
    unittest.main()
