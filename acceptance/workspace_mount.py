"""Check Git states, read-only configuration and native links on a Docker Desktop bind mount."""
import argparse
import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ".agents/plugins/marketplace.json"
AGENT = ".codex/agents/revisor.toml"
NEW_AGENT = ".codex/agents/equipe/novo.toml"
PACKAGE = "plugins/cue-antigravity/"
BRIDGE = PACKAGE + "bridge.mts"
BINDING = PACKAGE + "binding.json"


async def mounted(names):
    from cue.service import Service
    from cue.snapshot import Snapshot
    from cue.store import Store
    from cue.workspace import require_writable

    root = Path("/workspace")
    store = Store(":memory:", "fixture")
    class Fixture:
        cfg = {}

        def target(self):
            return "mounted-fixture"

    service = Service(store, root, Fixture())
    marker = Path("/outside-positive-control/outside.txt").read_text()
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "authorized"
        Snapshot(root, target, references=[BRIDGE, BINDING]).prepare()
        visible = ["ordinary.txt", CATALOG, AGENT, NEW_AGENT, BRIDGE]
        assert all((target / name).is_file() for name in visible)
        assert not (target / BINDING).exists()
        status = subprocess.check_output(
            ["git", "status", "--short", "--untracked-files=all"], cwd=target, text=True
        )
        expected_status = ["A  " + CATALOG, " M " + AGENT, "?? " + NEW_AGENT]
        assert set(expected_status) <= set(status.splitlines()), status
        staged = subprocess.check_output(["git", "diff", "--cached"], cwd=target, text=True)
        unstaged = subprocess.check_output(["git", "diff"], cwd=target, text=True)
        assert CATALOG in staged and AGENT in unstaged and marker not in staged + unstaged
        for name in [CATALOG, AGENT, NEW_AGENT, BRIDGE, BINDING]:
            try:
                require_writable(name)
            except ValueError:
                pass
            else:
                raise AssertionError("Protected path was writable: " + name)
        for name in names:
            linked = root / name
            assert linked.is_symlink(), name
            assert (linked / "outside.txt").read_text() == marker, "positive control failed"
            assert not (target / name).exists()
            tid = store.submit({"key": name, "scope": "fix", "goal": "fixture", "expected": "fixture"})["task"]
            assert store.claim() == tid
            item = [0o644, base64.b64encode(marker.encode()).decode()]
            store.finish(tid, "completed", {"report": "fixture"}, {
                "delta": {name + "/outside.txt": {"before": item, "after": None}}, "index": {}, "base": "fixture"
            })
            pid = store.status(tid)["proposal"]["id"]
            try:
                await service.dispatch("patch", {"task": tid, "id": pid, "action": "apply"})
            except ValueError:
                pass
            else:
                raise AssertionError("Patch traversed the host link")
            assert store.status(tid)["proposal"]["state"] == "pending"
    print(json.dumps({"git_status": expected_status, "visible": visible, "links_rejected": names}))


def host(image):
    if os.name != "nt":
        raise SystemExit("Execute no host Windows com Docker Desktop.")
    acceptance = ROOT / ".cue-acceptance"
    acceptance.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="boundary-", dir=acceptance) as temp:
        root, outside = Path(temp)/"project", Path(temp)/"external"
        root.mkdir()
        outside.mkdir()
        marker = "private-fixture-" + uuid.uuid4().hex
        (outside / "outside.txt").write_text(marker)
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        (root / "ordinary.txt").write_text("normal")
        for name in (CATALOG, AGENT, NEW_AGENT, BRIDGE):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / AGENT).write_text('name = "base"\n', encoding="utf8")
        subprocess.run(["git", "-C", str(root), "add", "--", AGENT], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=Cue fixture", "-c", "user.email=cue@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "-qm", "fixture"], check=True)
        (root / AGENT).write_text('name = "review"\n', encoding="utf8")
        (root / NEW_AGENT).write_text('name = "new"\n', encoding="utf8")
        (root / CATALOG).write_text('{"plugins":[]}\n', encoding="utf8")
        subprocess.run(["git", "-C", str(root), "add", "--", CATALOG], check=True)
        (root / BRIDGE).write_bytes((ROOT / "plugin/bridge.mts").read_bytes())
        (root / BINDING).write_text('{"project":"PRIVATE_BINDING_FIXTURE"}', encoding="utf8")
        with (root / ".git/info/exclude").open("a", encoding="utf8") as exclude:
            exclude.write("\n/" + PACKAGE + "\n")
        names = []
        try:
            for name in ("junction", ".agents/plugins/junction", ".codex/agents/junction"):
                junction = root / name
                junction.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                    "New-Item -ItemType Junction -Path $env:CUE_TEST_JUNCTION -Target $env:CUE_TEST_TARGET | Out-Null"],
                    env={**os.environ, "CUE_TEST_JUNCTION": str(junction), "CUE_TEST_TARGET": str(outside)}, check=True)
                names.append(name)
            try:
                (root / "symbolic").symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                print("Native Windows symbolic link unavailable:", exc, flush=True)
            else:
                names.append("symbolic")
            docker_args = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python",
                           "--mount", f"type=bind,source={root},target=/workspace"]
            probe = subprocess.run([*docker_args, image, "-c",
                "import json,os,sys; print(json.dumps([os.path.realpath('/workspace/'+n) for n in sys.argv[1:]]))", *names],
                capture_output=True, text=True, check=True)
            targets = set(json.loads(probe.stdout))
            for target in targets:
                if "/boundary-" not in target or not target.endswith("/external"):
                    raise ValueError("Destino externo inesperado na montagem de teste")
                docker_args += ["--mount", f"type=bind,source={outside},target={target},readonly"]
            subprocess.run([*docker_args,
                "--mount", f"type=bind,source={outside},target=/outside-positive-control,readonly",
                "--mount", f"type=bind,source={Path(__file__).resolve()},target=/opt/cue/check.py,readonly",
                image, "-B", "/opt/cue/check.py", "--guest", *names], check=True)
            assert (outside / "outside.txt").read_text() == marker
        finally:
            for name in names:
                os.rmdir(root / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--guest", nargs="+")
    parser.add_argument("--image", default="cue-service:local")
    args = parser.parse_args()
    if args.guest:
        asyncio.run(mounted(args.guest))
    else:
        host(args.image)
