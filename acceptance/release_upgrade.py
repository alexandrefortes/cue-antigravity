"""Migrate a project-bound Cue release into a disposable personal Codex profile."""
import argparse
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from fixture import ROOT
from codex_host import disposable_profile
from migration_check import mounts, offline_receipt, state_receipt
from personal_host import verified_calls
from project_session import desktop_env, verify
from setup_cue import docker, ensure_volume, host_path, identity, ready_service, service_id, verify_volume
from cue.names import container_name
from cue.personal import MARKET, PACKAGE
from cue.runtime import profile_id


def version(sources):
    return json.loads((sources / "plugin/plugin.json").read_bytes())["version"]


def cli(sources, profile, action, *args):
    run = subprocess.run([sys.executable, "-B", str(sources / "setup_cue.py"), action, *map(str, args)],
                         cwd=sources, env=desktop_env(profile, local_only=True), capture_output=True,
                         encoding="utf8", errors="replace")
    if run.returncode:
        raise RuntimeError(f"{action} failed: {run.stderr.strip()}")
    return run.stdout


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
        config = f'[projects.{json.dumps(str(root))}]\ntrust_level="trusted"\n'
        for tool in ("info", "list"):
            config += f'\n[plugins."{PACKAGE}@{MARKET}".mcp_servers.cue.tools.{tool}]\napproval_mode="approve"\n'
        (profile / "config.toml").write_text(config, encoding="utf8")
        (root / "user-note.txt").write_bytes(b"staged version\n")
        subprocess.run(["git", "-C", str(root), "add", "--", "user-note.txt"], check=True)
        (root / "user-note.txt").write_bytes(b"work in progress\n")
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
s.permission(t, {'action': 'test', 'argv': ['python', '-V']})
s.finish(t, 'completed', {'report': 'synthetic history'}, {
    'base': 'synthetic', 'index': {}, 'delta': {'proposed.txt': {'before': None, 'after': [420, 'YQ==']}}
})
assert s.status(t)['proposal']['state'] == 'pending'
s.db.execute("UPDATE tasks SET cleanup='clean' WHERE id=?", (t,))
s.db.close()
print(t)
"""
        task = docker("run", "--rm", "--network", "none", "--read-only", "--volume",
                      f"cue-{project}-state:/state", "--entrypoint", "python", image, "-c", seed, project)
        cli(baseline, profile, "install", "--root", root, "--service-image", image, "--codex", binary,
            "--test-json", json.dumps(["python", "-V"]))
        current = service_id(project)
        ready_service(current, project)
        assert docker("exec", current, "cat", "/workspace/user-note.txt") == "work in progress"
        before = verify(binary, root, [task], profile, expected_version=version(baseline), local_only=True)
        print("PASS baseline:", json.dumps(before), flush=True)
        yield root, profile, before, state_receipt(current), mounts(current)


def delete_personal_volume(project, role):
    name = f"cue-{project}-{role}"
    if name in docker("volume", "ls", "-q", "--filter", "name=" + name).splitlines():
        docker("volume", "rm", verify_volume(project, role, personal=True))


def check(binary, baseline, previous_image, image, provider="cue-antigravity:local"):
    previous_version, expected_version = version(baseline), version(ROOT)
    if previous_version not in ("0.3.0", "0.3.1"):
        raise ValueError("Supply the project-bound 0.3.0 or 0.3.1 sources and matching service image.")
    with previous_fixture(binary, baseline, previous_image) as fixture, ExitStack() as cleanup:
        root, profile, before, receipt, previous_mounts = fixture
        project = identity(root)
        runtime = profile_id(profile, project)
        account = profile_id(profile, "account")
        for storage, role in ((runtime, "state"), (runtime, "profile"), (account, "profile")):
            name = f"cue-{storage}-{role}"
            assert name not in docker("volume", "ls", "-q", "--filter", "name=" + name).splitlines()
            cleanup.callback(delete_personal_volume, storage, role)
        assert service_id(runtime) is None
        cleanup.callback(clean_services, runtime)
        index = (root / ".git/index").read_bytes()
        old_cache = Path(before["cache"])
        upgrade = ("--profile", profile, "--service-image", image, "--provider-image", provider, "--codex", binary)
        cli(ROOT, profile, "upgrade", *upgrade)
        # The explicit fixture root confines cleanup to this disposable checkout.
        migration = json.loads(cli(ROOT, profile, "migrate-legacy", "--profile", profile, "--root", root))
        assert [row["project"] for row in migration] == [project]
        assert service_id(project) is None
        assert json.loads(cli(ROOT, profile, "migrate-legacy", "--profile", profile, "--root", root)) == []
        assert offline_receipt(project, previous_image) == receipt
        for role in ("state", "profile"):
            verify_volume(project, role)
        assert not (root / "plugins/cue-antigravity").exists()
        assert not (old_cache / "bridge.mts").exists()
        assert (root / ".git/index").read_bytes() == index
        assert (root / "user-note.txt").read_bytes() == b"work in progress\n"

        after = verified_calls(binary, root, [("info", {}), ("list", {})], profile)
        info, queue = (call["result"] for call in after["calls"])
        assert info["package"] == PACKAGE and info["marketplace"] == MARKET and info["project"] == project
        assert Path(info["root"]).resolve(strict=True) == root and info["routing_source"] == "turn-workspace"
        assert info["bridge_version"] == info["service_version"] == expected_version
        assert after["thread"] != before["thread"]
        cache = Path(info["loaded_package"]).resolve(strict=True)
        assert cache == profile / "plugins/cache" / MARKET / PACKAGE / expected_version and cache != old_cache
        source = profile / "cue/marketplace/plugins" / PACKAGE
        files = [file.relative_to(source) for file in source.rglob("*") if file.is_file()]
        assert files and all((source / file).read_bytes() == (cache / file).read_bytes() for file in files)
        assert not (source / "binding.json").exists()
        assert sorted(item["task"] for item in queue) == before["ids"] == receipt["ids"]

        current = service_id(runtime)
        current_receipt = state_receipt(current)
        assert current_receipt == receipt, {name: (old, current_receipt[name])
                                            for name, old in receipt.items() if current_receipt[name] != old}
        current_mounts = mounts(current)
        assert host_path(current_mounts["/workspace"]) == host_path(previous_mounts["/workspace"]) == host_path(str(root)), (
            current_mounts, previous_mounts, root)
        assert docker("exec", current, "cat", "/workspace/user-note.txt") == "work in progress"
        assert current_mounts["/state"] == verify_volume(runtime, "state", personal=True) != previous_mounts["/state"]
        verify_volume(runtime, "profile", personal=True)
        verify_volume(account, "profile", personal=True)
        image_id = docker("inspect", "--format", "{{.Image}}", current)
        assert image_id == docker("image", "inspect", "--format", "{{.Id}}", image)
        observed = [profile / "config.toml", profile / "cue/marketplace/.agents/plugins/marketplace.json",
                    profile / "cue/runtime.json", source / "bridge.mts", cache / "bridge.mts"]
        timestamps = [p.stat().st_mtime_ns for p in observed]
        cli(ROOT, profile, "upgrade", *upgrade)
        assert timestamps == [p.stat().st_mtime_ns for p in observed]
        assert service_id(runtime) == current and state_receipt(current) == receipt
        print(f"PASS {previous_version} -> {expected_version}:", json.dumps({
            "old_thread":before["thread"], "new_thread":after["thread"], "info":info,
            "ids":before["ids"], "sqlite":receipt, "old_mounts":previous_mounts, "new_mounts":current_mounts,
            "image":image_id, "cache_files_checked":len(files), "repeat_upgrade_unchanged":True}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path, help="Extracted sources of the previous release")
    parser.add_argument("--previous-image", required=True, help="Service image matching the baseline sources")
    parser.add_argument("--image", required=True, help="Candidate service image")
    parser.add_argument("--provider-image", default="cue-antigravity:local", help="Existing local provider image")
    args = parser.parse_args()
    check(args.codex.resolve(strict=True), args.baseline.resolve(strict=True), args.previous_image,
          args.image, args.provider_image)
