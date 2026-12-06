"""One authenticated native ACP investigation in a small disposable checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid

from fixture import ROOT
from mcp import Client
from personal_host import verified_calls
from cue import __version__


GOAL = (
    "Revise as alterações locais deste repositório, incluindo as staged, unstaged e "
    "os arquivos novos relacionados. Identifique eventuais inconsistências funcionais "
    "e apresente evidências com arquivo e linha. Preserve integralmente o checkout. "
    "Responda de forma concisa."
)


def git(root, *args):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=root, env=env)


def state(root):
    data = {
        "head": git(root, "rev-parse", "HEAD").strip().decode(),
        "index": hashlib.sha256((root / ".git/index").read_bytes()).hexdigest(),
    }
    for name, args in (("status", ("status", "--short", "--untracked-files=all")),
                       ("staged", ("diff", "--cached")), ("unstaged", ("diff",))):
        data[name] = hashlib.sha256(git(root, *args)).hexdigest()
    data["files"] = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
        if name and (root / name).is_file()
    }
    return data


def write(root, name, body):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="\n")


def prepare(parent):
    root = parent / "repo"
    root.mkdir(parents=True)
    git(root, "init", "-q")
    write(root, "server.py", "DEFAULT_PORT = 8000\n")
    write(root, "runner.py", "from server import DEFAULT_PORT\n\nport = DEFAULT_PORT\n")
    write(root, "config.py", 'HOST = "127.0.0.1"\nTRACE = False\n')
    write(root, "AGENTS.md", "# Review instructions\nConsult .agents/ and .codex/ guidance that applies to the changes.\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=Cue Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture baseline")
    write(root, "server.py", "DEFAULT_PORT = 9000\n")
    write(root, "config.py", 'HOST = "localhost"\nTRACE = False\n')
    git(root, "add", "server.py", "config.py")
    write(root, "config.py", 'HOST = "localhost"\nTRACE = True\n')
    write(root, "runner.py", "from server import DEFAULT_PORT\n\nport = DEFAULT_PORT\nprint(port)\n")
    write(root, "client.py", 'URL = "http://localhost:8000"\n')
    write(root, ".agents/review.md", "The built-in client and server must use the same default port.\n")
    write(root, ".codex/usage.md", "The runner inherits DEFAULT_PORT from server.py.\n")
    expected = {"staged": ["server.py"], "unstaged": ["runner.py"], "partially_staged": ["config.py"],
                "new": ["client.py", ".agents/review.md", ".codex/usage.md"],
                "finding": {"path": "client.py", "line": 1, "stale": 8000, "expected": 9000}}
    (parent / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    (parent / "before.json").write_text(json.dumps(state(root), indent=2), encoding="utf-8")


def choose_model(models, family):
    candidates = [item for item in models if "high" in item["efforts"]]
    if family == "opus":
        return next((item for item in candidates if "opus" in item["name"].lower() and "5.5" in item["name"]), None)
    candidates = [item for item in candidates if item["model"].lower().startswith("gemini-")]
    preferred = ("gemini-4-carbon", "gemini-4-neon", "gemini-3.1-pro")
    for variant in preferred:
        match = next((item for item in candidates if item["model"].lower().startswith(variant)), None)
        if match is not None:
            return match
    return candidates[0] if candidates else None


def run(binary, parent, profile, direct=False, family="opus"):
    root = parent / "repo"
    before = json.loads((parent / "before.json").read_text(encoding="utf-8"))
    if state(root) != before:
        raise ValueError("O checkout descartável divergiu do controle pré-registrado")
    if (parent / "submitted.json").exists():
        raise ValueError("A investigação real já foi iniciada; consulte a tarefa existente")
    approved = lambda _: "accept"  # The requested read and single investigation are already authorized.

    def calls(*arguments):
        if direct:
            package = profile / "plugins/cache/cue-personal/cue-antigravity" / __version__
            client = Client(root, package)
            try:
                return [client.call(name, **args) for name, args in arguments]
            finally:
                client.close()
        turn = verified_calls(binary, root, arguments, profile, on_elicitation=approved,
                              timeout=1000, trust_checkout=True)
        return [item["result"] for item in turn["calls"]]

    info, models = calls(("info", {}), ("models", {}))
    (parent / "installation.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    if info["service_version"] != __version__ or info["bridge_version"] != __version__:
        raise ValueError("O Desktop ainda não carregou a atualização do Cue")
    selection = choose_model(models, family)
    if not selection:
        model = "Claude Opus 5.5" if family == "opus" else "Gemini"
        raise ValueError(f"O catálogo autenticado não anunciou {model} com esforço high")
    args = {"key": "live-native-" + uuid.uuid4().hex, "goal": GOAL,
            "expected": "Parecer conciso com evidências de arquivo e linha.", "scope": "investigate",
            "model": selection["model"], "effort": "high", "required_evidence": ["git"]}
    with (parent / "submitted.json").open("x", encoding="utf-8") as stream:
        json.dump({"key": args["key"], "model": args["model"], "effort": args["effort"]}, stream)
    try:
        answer, = calls(("consult", args))
        (parent / "consult.json").write_text(json.dumps(answer, ensure_ascii=False, indent=2), encoding="utf-8")
        detail, = calls(("result", {"task": answer["task"]}))
        (parent / "result.json").write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
        report = answer.get("report", "")
        checks = {
            "completed": answer["state"] == "completed",
            "selected": answer["selection"] == {"model": selection["model"], "effort": "high"},
            "git_observed": answer.get("git_used", False),
            "native_tools": bool(detail["result"].get("observed_tools")),
            "agent_config_observed": set(detail["result"].get("opened", ())) >= {".agents/review.md", ".codex/usage.md"},
            "known_finding": all(term in report for term in ("client.py", "8000", "9000")),
            "checkout_unchanged": state(root) == before,
        }
        print(json.dumps({"task": answer["task"], "selection": answer["selection"], "checks": checks,
                          "context_usage": answer.get("context_usage")}, ensure_ascii=False), flush=True)
        if not all(checks.values()):
            raise SystemExit(2)
    finally:
        (parent / "after.json").write_text(json.dumps(state(root), indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--direct-mcp", action="store_true", help="Use the installed stdio bridge with MCP roots")
    parser.add_argument("--model-family", choices=("opus", "gemini"), default="opus")
    options = parser.parse_args()
    parent = options.fixture.resolve()
    if not parent.is_relative_to(ROOT / ".cue-acceptance") or parent == ROOT / ".cue-acceptance":
        parser.error("Use um novo diretório privado dentro de .cue-acceptance")
    if options.action == "prepare":
        prepare(parent)
    elif not options.codex and not (options.direct_mcp and options.profile):
        parser.error("Indique o binário do Desktop ou o perfil com --direct-mcp")
    else:
        run(options.codex, parent, options.profile, options.direct_mcp, options.model_family)
