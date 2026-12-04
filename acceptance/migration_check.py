"""Exercise an installed 0.2.3 service, two local queues and a control in one disposable Desktop profile."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid

from fixture import prepare, ROOT
from docker_check import eventually
from mcp import Client
from project_session import verify
from setup_cue import docker, ensure_volume, identity, service_id, start_service, targets
from cue.names import container_name


STATE_QUERY = """
import sqlite3,json,hashlib
c=sqlite3.connect('file:'+database+'?mode=ro',uri=True)
c.execute('BEGIN')
receipt={name:hashlib.sha256(json.dumps(c.execute('SELECT * FROM '+name+' ORDER BY rowid').fetchall()).encode()).hexdigest()
         for name in ('binding','tasks','events','proposals','approvals')}
receipt['ids']=[r[0] for r in c.execute('SELECT id FROM tasks ORDER BY id')]
print(json.dumps(receipt))
"""


def state_receipt(service):
    # A single read transaction. Keep task bodies, approvals and proposals out of the caller's logs.
    return json.loads(docker("exec", service, "python", "-c", "database='/state/tasks.sqlite'\n"+STATE_QUERY))


def offline_receipt(project, image):
    # SQLite may need to reconstruct its WAL index after the last connection closes.
    # Allow that only on a private copy of the stopped database and its existing WAL.
    assert service_id(project) is None
    copy = """
from pathlib import Path
from shutil import copyfile
database='/tmp/tasks.sqlite'
for ext in ('','-wal'):
    src=Path('/state/tasks.sqlite'+ext)
    if src.exists():
        copyfile(src, database+ext)
"""
    return json.loads(docker("run", "--rm", "--network", "none", "--read-only", "--tmpfs","/tmp:size=256m",
                             "--volume",f"cue-{project}-state:/state:ro","--entrypoint","python",image,
                             "-c",copy+STATE_QUERY))


def mounts(service):
    info = json.loads(docker("inspect", service))[0]
    return {m["Destination"]: m.get("Name") or m["Source"] for m in info["Mounts"] if m["Destination"] in ("/state", "/workspace")}


def check(binary, legacy, previous_image, image):
    assert json.loads((legacy / "plugin/plugin.json").read_bytes())["version"] == "0.2.3"
    work = ROOT / ".cue-acceptance"
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="migration-", dir=work)))
        a, b, control = (scratch / label for label in ("A", "B", "C"))
        control.mkdir()
        subprocess.run(["git", "init", "-q", str(control)], check=True)
        profile = scratch / "profile"
        profile.mkdir()
        (profile / "config.toml").write_text("\n".join("[projects."+json.dumps(str(p))+']\ntrust_level="trusted"\n' for p in (a,b,control)))
        env = {**os.environ, "CODEX_HOME": str(profile)}
        fake_tag = "cue-acceptance/acp:" + uuid.uuid4().hex
        docker("build", "-q", "-t", fake_tag, str(ROOT / "acceptance/provider"))
        stack.callback(docker, "image", "rm", fake_tag)
        fake = docker("image", "inspect", "--format", "{{.Id}}", fake_tag)
        keys = {}

        def remove_fixture(project):
            for cid in docker("ps", "-aq", "--filter", "label=io.cue.project=" + project).split():
                docker("rm", "-f", cid)

        def setup(root):
            project = identity(root)
            prepare(root.name, scratch)
            stack.callback(docker, "rm", "-f", container_name(root, project, "demo"))
            for role in ("state", "profile"):
                stack.callback(docker, "volume", "rm", ensure_volume(project, role))
            stack.callback(remove_fixture, project)
            catalog = root / ".claude-plugin/marketplace.json"
            catalog.parent.mkdir()
            neighbor = root/"plugins/neighbor"
            neighbor.mkdir(parents=True)
            (neighbor/"plugin.json").write_text(json.dumps({"name":"neighbor","version":"1.0.0","description":"fixture"}))
            neighbor_entry = {"name":"neighbor", "source":{"source":"local","path":"./plugins/neighbor"},
                              "policy":{"installation":"AVAILABLE","authentication":"ON_INSTALL"},"category":"Education"}
            catalog.write_text(json.dumps({"name": "cue-fixture-"+root.name.lower(), "plugins": [neighbor_entry]}))
            subprocess.run([sys.executable, "-B", "-c",
                "from setup_cue import *; root=Path(sys.argv[1]); install_package(root,identity(root))", str(root)],
                cwd=legacy, check=True)
            if root == a:
                shutil.copytree(root/".cue-plugin", scratch/"old-bridge")
            (root/"obsolete.bin").write_bytes(b"old")
            cfg = dict(project=project, target=targets(root)[0], test=["python", "test_target.py"],
                       slots=2, signer="", network=None, provider=fake)
            svc = start_service(root, cfg, previous_image)
            old = Client(root, root / ".cue-plugin")
            try:
                goal = "patch-correct" if root == a else "separate-queue-B"
                req = dict(key="legacy-"+root.name, goal=goal, expected="fixture", scope="propose" if root==a else "investigate")
                hist = old.call("delegate", **req)["task"]
                done = old.wait(hist)
                result = old.call("result", task=hist)["result"]
                assert done["state"] == "completed", result
                assert ("got 17" if root == a else "got 23") in result["tests"][0]["output"]
                if root == a:
                    assert old.call("patch", task=hist, id=result["proposal"], action="inspect")["state"] == "pending"
                eventually(lambda: old.call("status", task=hist)["cleanup"] == "clean")
                try:
                    old.call("delegate", **{**req, "access":"text_only"})
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("Serviço antigo aceitou modalidade desconhecida")
            finally:
                old.close()
            keys[root] = (req, hist)
            return state_receipt(svc), mounts(svc), (root/".cue-plugin/binding.json").read_bytes()

        def cli(action, root):
            subprocess.run([sys.executable, "-B", str(ROOT/"setup_cue.py"), action, "--root", str(root),
                            "--service-image", image, "--codex", binary], env=env, check=True)

        initial = {root:setup(root) for root in (a,b)}
        # Recreate the historical Desktop installation in this disposable profile only.
        # plugin add globally enables the package. Leave both installed with global=false
        # and the original repo-local enabled=true, exactly as on an already repaired host.
        for root in (a,b):
            binding = json.loads(initial[root][2])
            key = binding["package"] + "@" + binding["marketplace"]
            for cmd in (["marketplace","add",str(root),"--json"],["add",key,"--json"]):
                subprocess.run([binary,"plugin",*cmd], cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
        conf = profile/"config.toml"
        content = conf.read_text(encoding="utf-8")
        assert {p["enabled"] for p in tomllib.loads(content)["plugins"].values()} == {True}
        conf.write_text(content.replace("enabled = true", "enabled = false"), encoding="utf-8")
        for root in (a,b):
            binding = json.loads(initial[root][2])
            cache = profile/"plugins/cache"/binding["marketplace"]/binding["package"]/"0.2.3"
            assert (cache/"bridge.mts").read_bytes() == (root/".cue-plugin/bridge.mts").read_bytes()
        for root in (a,b):
            receipt, previous_mounts, binding = initial[root]
            index = (root/".git/index").read_bytes()
            cli("upgrade" if root == a else "install", root)
            cli("refresh-plugin", root)
            svc = service_id(identity(root))
            assert state_receipt(svc) == receipt and mounts(svc) == previous_mounts
            assert json.loads((root/"plugins/cue-antigravity/binding.json").read_bytes()) == json.loads(binding)
            assert (root/".git/index").read_bytes() == index
            client = Client(root)
            try:
                req, hist = keys[root]
                assert client.call("delegate", **req)["task"] == hist
                assert client.call("delegate", **{**req,"access":"project","adapter":"cue-antigravity"})["task"] == hist
            finally:
                client.close()
            verified = verify(binary, root, receipt["ids"], profile)
            print(f"PASS 0.2.3 -> {verified['version']}:", json.dumps(verified), flush=True)
        print("PASS control:", json.dumps(verify(binary, control, None, profile)), flush=True)
        print("PASS both queues use one profile and distinct target.py results; proposal, tables, mounts and index preserved", flush=True)
        old_client = Client(a, scratch/"old-bridge")
        try:
            assert [r["task"] for r in old_client.call("list")] == initial[a][0]["ids"]
        finally:
            old_client.close()

        project = identity(a)
        volume = ensure_volume(project, "profile")
        def profile_cmd(*args):
            return docker("run","--rm","--network","none","--volume",volume+":/home/agent","--entrypoint","sh",fake,"-c",*args)
        profile_cmd("touch /home/agent/record-wire")
        git_marker, test_marker = "git-"+uuid.uuid4().hex, "test-"+uuid.uuid4().hex
        (a/"proof-git.txt").write_text(git_marker)
        subprocess.run(["git", "-C", str(a), "add", "--", "proof-git.txt"], check=True)
        with (a/"test_target.py").open("r+") as f:
            original = f.read()
            f.seek(0)
            split = len(test_marker) // 2
            f.write(f"print({test_marker[:split]!r} + {test_marker[split:]!r})\n"+original)
        client = Client(a)
        stack.callback(client.close)
        dev = container_name(a,project,"demo")
        docker("stop", "-t", "0", dev)
        def consult(key, **args):
            reply = client.call("consult", key=key, goal=key, scope="investigate", expected="brief", **args)
            assert reply["state"] == "completed", reply
            return reply
        first = consult("textual-one", access="text_only")
        second = consult("textual-two", previous=first["task"])
        for r in (first, second):
            assert r["access"] == "text_only" and not r["git_used"] and r["files_opened"] == r["tests_run"] == 0
        wire = profile_cmd("cat /home/agent/wire.jsonl")
        assert "session/load" in wire and "session/new" in wire and git_marker not in wire and test_marker not in wire
        docker("start", dev)
        proof = consult("project-evidence", access="project", required_evidence=["git","test"])
        assert proof["git_used"] and proof["test_exit_codes"] == [1] and proof["files_opened"] == 1, proof
        wire = profile_cmd("cat /home/agent/wire.jsonl")
        evidence = {}
        for line in wire.splitlines():
            direction, message = json.loads(line)
            if direction == "in" and message.get("method") == "session/prompt":
                prompt = message["params"]["prompt"][0]["text"]
                if prompt.startswith("{"):
                    packet = json.loads(prompt)
                    evidence[packet["action"]] = packet.get("result")
        assert git_marker in json.dumps(evidence["git"]) and test_marker not in json.dumps(evidence["git"])
        assert test_marker in evidence["test"]["output"]
        print("PASS text_only and inherited reply with target stopped; project ACP contains both markers, exit 1", flush=True)

        # Restart the old image against state written by both releases in this fixture.
        eventually(lambda: all(r["cleanup"] == "clean" for r in client.call("list")))
        current = service_id(project)
        before_rollback = state_receipt(current)
        rollback, = docker("ps","-aq","--no-trunc","--filter","name=^/cue-rollback-"+project+"-").split()
        docker("stop","-t","0",current)
        docker("rename",current, "cue-rollback-"+project+"-"+current[:12])
        docker("start",rollback)
        try:
            eventually(lambda: len(client.call("list")) == len(before_rollback["ids"]))
            try:
                client.call("consult",key="mixed-version",access="text_only",scope="investigate",goal="text",expected="text")
            except RuntimeError as err:
                assert "contrato" in str(err).lower(), str(err)
            else:
                raise AssertionError("Ponte nova aceitou text_only sobre serviço antigo")
            assert state_receipt(rollback) == before_rollback
        finally:
            docker("stop","-t","0",rollback)
            docker("rename",current,container_name(a,project,"service"))
            docker("start",current)
        print("PASS both bridge/service combinations and SQLite rollback after new work", flush=True)

        # Simulate interrupted legacy removal: only its catalog entry and bound service remain.
        (b/"plugins/cue-antigravity").rename(scratch/"removed-package-B")
        (b/".codex/config.toml").rename(scratch/"removed-config-B")
        catalog_b = b/".claude-plugin/marketplace.json"
        previous = json.loads(catalog_b.read_bytes())
        previous["plugins"][1]["source"]["path"] = "./.cue-plugin"
        catalog_b.write_text(json.dumps(previous))
        neighbor_bytes = (b/"plugins/neighbor/plugin.json").read_bytes()
        cli("uninstall", b)
        cli("uninstall", b)
        assert json.loads(catalog_b.read_bytes())["plugins"] == previous["plugins"][:1]
        assert (b/"plugins/neighbor/plugin.json").read_bytes() == neighbor_bytes
        assert offline_receipt(identity(b),image) == initial[b][0]
        print("PASS partial legacy uninstall:", json.dumps(verify(binary, b, None, profile, "neighbor")), flush=True)
        for role in ("state","profile"):
            assert docker("volume","inspect","--format","{{.Name}}","cue-"+identity(b)+"-"+role)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--previous-image", required=True)
    parser.add_argument("--image", required=True)
    opt = parser.parse_args()
    check(opt.codex, opt.baseline.resolve(), opt.previous_image, opt.image)
