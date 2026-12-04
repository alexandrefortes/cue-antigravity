"""Upgrade an earlier packaged release in one disposable project and Desktop profile."""
import argparse
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from fixture import ROOT
from codex_host import disposable_profile
from migration_check import mounts, state_receipt
from project_session import desktop_env, verify
from setup_cue import docker, ensure_volume, identity, ready_service, service_id
from cue.names import container_name


def version(sources):
    return json.loads((sources / "plugin/plugin.json").read_bytes())["version"]


def cli(sources, binary, root, profile, action, image):
    command = [sys.executable, "-B", str(sources / "setup_cue.py"), action, "--root", str(root),
               "--service-image", image, "--codex", str(binary)]
    if action == "install":
        command += ["--test-json", json.dumps(["python", "-V"])]
    subprocess.run(command, cwd=sources, env=desktop_env(profile, local_only=True), check=True)


def clean_services(project):
    ids = docker("ps", "-aq", "--filter", "label=io.cue.project=" + project,
                 "--filter", "label=io.cue.role=service").split()
    for cid in ids:
        docker("rm", "-f", cid)


@contextmanager
def previous_fixture(binary, baseline, image):
    work = ROOT / ".cue-acceptance"
    work.mkdir(exist_ok=True)
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="release-upgrade-", dir=work)))
        root = scratch / "project"
        profile = Path(stack.enter_context(disposable_profile(scratch)))
        root.mkdir()
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (profile / "config.toml").write_text(f'[projects.{json.dumps(str(root))}]\ntrust_level="trusted"\n',
                                             encoding="utf8")
        project = identity(root)
        dev = container_name(root, project, "demo")
        docker("run", "-d", "--name", dev, "--network", "none", "--volume", str(root) + ":/project",
               "--entrypoint", "sleep", image, "infinity")
        stack.callback(docker, "rm", "-f", dev)
        for role in ("state", "profile"):
            stack.callback(docker, "volume", "rm", ensure_volume(project, role))
        stack.callback(clean_services, project)
        # Seed a terminal task with the baseline Store before starting the service. No provider login is needed.
        seed = """import sys
from cue.store import Store
s = Store('/state/tasks.sqlite', sys.argv[1])
t = s.submit(dict(key='release-fixture', goal='fixture', scope='investigate', expected='report'))['task']
assert s.claim() == t
s.finish(t, 'completed', {'report': 'synthetic history'})
s.db.execute("UPDATE tasks SET cleanup='clean' WHERE id=?", (t,))
s.db.close()
print(t)
"""
        task = docker("run", "--rm", "--network", "none", "--read-only", "--volume",
                      f"cue-{project}-state:/state", "--entrypoint", "python", image, "-c", seed, project)
        cli(baseline, binary, root, profile, "install", image)
        current = service_id(project)
        ready_service(current, project)
        before = verify(binary, root, [task], profile, expected_version=version(baseline), local_only=True)
        print("PASS baseline:", json.dumps(before), flush=True)
        yield root, profile, before, state_receipt(current), mounts(current)


def check(binary, baseline, previous_image, image):
    previous_version, expected_version = version(baseline), version(ROOT)
    if previous_version == expected_version:
        raise ValueError("Forneça fontes de uma versão anterior para testar a mudança de versão")
    with previous_fixture(binary, baseline, previous_image) as (root, profile, before, receipt, previous_mounts):
        cli(ROOT, binary, root, profile, "upgrade", image)
        current = service_id(identity(root))
        current_receipt = state_receipt(current)
        assert current_receipt == receipt, {name: (old, current_receipt[name])
                                            for name, old in receipt.items() if current_receipt[name] != old}
        current_mounts = mounts(current)
        assert current_mounts == previous_mounts, {"before": previous_mounts, "after": current_mounts}
        print("PASS SQLite tables and mounts:", json.dumps({"tables": receipt, "mounts": current_mounts}), flush=True)
        after = verify(binary, root, before["ids"], profile, expected_version=expected_version, local_only=True)
        assert before["thread"] != after["thread"] and before["cache"] != after["cache"]
        print(f"PASS {previous_version} -> {expected_version}:", json.dumps(after), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path, help="Extracted sources of the previous release")
    parser.add_argument("--previous-image", required=True, help="Service image matching the baseline sources")
    parser.add_argument("--image", required=True, help="Candidate service image")
    args = parser.parse_args()
    check(args.codex.resolve(strict=True), args.baseline.resolve(strict=True), args.previous_image, args.image)
