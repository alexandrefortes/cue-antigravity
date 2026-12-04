"""Check native Windows links on an actual Docker Desktop bind mount."""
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


async def mounted(names):
    from cue.service import Service
    from cue.store import Store
    from cue.workspace import ProjectView

    root = Path("/workspace")
    store = Store(":memory:", "fixture")
    # The real service dispatches apply and the production worker dispatches
    # read/list/git/write. Only the external ACP peer and target lookup are synthetic.
    from cue.worker import Worker

    class Controller:
        cfg = {}
        def target(self):
            return "mounted-fixture"
        async def provider(self, task):
            return None

    actions = [{"action": "list"}, {"action": "git"}]
    for name in names:
        actions += [{"action": "read", "path": name + "/outside.txt"},
                    {"action": "write", "path": name + "/outside.txt", "text": "unexpected"}]
    actions.append({"action": "final", "report": "boundary checked"})
    observations = []
    class Peer:
        version = {"name": "synthetic"}
        def __init__(self, proc):
            self.actions = iter(actions)
        async def start(self, previous):
            return "fixture-session"
        async def turn(self, prompt):
            observations.append(prompt)
            return next(self.actions)
        async def close(self):
            pass

    controller = Controller()
    service = Service(store, root, controller, Peer)
    receipt = await service.dispatch("delegate", {"key": "boundary", "scope": "propose",
        "goal": "Check mounted files", "expected": "Boundary checked", "access": "project"})
    task = receipt["task"]
    assert store.claim() == task
    await Worker(store, root, controller, Peer).run(task)
    result = (await service.dispatch("result", {"task": task}))["result"]
    assert store.status(task)["state"] == "completed", result
    assert not result.get("proposal") and not result.get("opened"), result
    prompts = "\n".join(observations)
    assert "ordinary.txt" in prompts and "outside.txt" not in json.dumps(ProjectView(root).discover())
    snap = ProjectView(root).materialize()
    assert set(snap["files"]) == {"ordinary.txt"}, snap.keys()
    marker = Path("/outside-positive-control/outside.txt").read_text()
    assert marker not in prompts and marker not in json.dumps(result)

    for name in names:
        linked = root / name
        assert linked.is_symlink(), name + " not represented as a link"
        # The target is mounted in the guest at the resolved link destination
        # to distinguish a policy denial from a broken symlink.
        assert (linked / "outside.txt").read_text() == marker, "positive control failed: " + name
        tid = store.submit({"key": name, "scope": "fix", "goal": "fixture", "expected": "fixture"})["task"]
        assert store.claim() == tid
        item = [0o644, base64.b64encode(marker.encode()).decode()]
        store.finish(tid, "completed", {"report": "fixture"}, {"delta": {
            name + "/outside.txt": {"before": item, "after": None}}, "index": {}, "base": "fixture"})
        pid = store.status(tid)["proposal"]["id"]
        try:
            await service.dispatch("patch", {"task": tid, "id": pid, "action": "apply"})
        except ValueError as exc:
            assert "escopo" in str(exc)
        else:
            raise AssertionError("A linked proposal was accepted")
        assert store.status(tid)["proposal"]["state"] == "pending"

    print(json.dumps({"mounted_links": names, "outside_marker_reachable": True,
                      "list_read_git_materialize_write_apply": "passed", "provider_steps": len(observations)}))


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
        junction = root / "junction"
        subprocess.run(["powershell.exe", "-NoProfile", "-Command",
            "New-Item -ItemType Junction -Path $env:CUE_TEST_JUNCTION -Target $env:CUE_TEST_TARGET | Out-Null"],
            env={**os.environ, "CUE_TEST_JUNCTION": str(junction), "CUE_TEST_TARGET": str(outside)}, check=True)
        names = ["junction"]
        try:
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
                "--mount", f"type=bind,source={ROOT / 'cue'},target=/opt/cue/cue,readonly",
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
