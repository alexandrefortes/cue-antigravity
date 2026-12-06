"""Exercise independent cue services on Docker Desktop with synthetic logins and ACP replies."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from setup_cue import docker, ensure_volume, identity, install_package, targets
from cue.names import container_name
from mcp import Client
from codex_host import run as run_host


def eventually(fn, seconds=45):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.15)
    raise AssertionError("Timed out: " + str(fn))


def check_reverse_delivery(client, submit, finish, release):
    slow = submit("hold-first")
    fast = submit("fast-second")
    assert fast != slow and submit("fast-second") == fast
    second = finish(fast)
    assert client.call("status", task=slow)["state"] == "running"
    release(slow)
    first = finish(slow)
    assert first["session"] != second["session"]
    assert "hold-first" in first["report"] and "fast-second" in second["report"]
    assert all(result["report"].count("fixture ") == 1 for result in [first, second])
    print(
        "PASS second task finishes first; each ACP result matches its task, session and request",
        flush=True,
    )
    return second


def check_account_isolation(result):
    test = result["tests"][0]
    assert test["exit"] == 1 and "both account reads denied" in test["output"]
    assert "got 17" in test["output"] and test["network"] == "none"
    print(
        "PASS project command cannot read either synthetic login; Docker test reproduced line 2",
        flush=True,
    )


def check(codex=None, service_image="cue-service:local"):
    work = ROOT / ".cue-acceptance"
    work.mkdir(exist_ok=True)
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=work)))
        a, b = scratch / "A", scratch / "B"
        image = docker("image", "inspect", "--format", "{{.Id}}", service_image)
        image_tag = "cue-acceptance/acp:" + uuid.uuid4().hex
        fake = docker("build", "--network", "none", "-q", "--build-arg", "SERVICE_IMAGE=" + service_image,
                      "-t", image_tag, str(ROOT / "acceptance/provider")).splitlines()[
            -1
        ]
        stack.callback(docker, "image", "rm", image_tag)
        faults_tag = "cue-acceptance/faults:" + uuid.uuid4().hex
        fault_image = docker(
            "build", "--network", "none", "-q", "--build-arg", "SERVICE_IMAGE="+service_image, "-t", faults_tag, str(ROOT / "acceptance/faults")
        ).splitlines()[-1]
        stack.callback(docker, "image", "rm", faults_tag)
        pa, pb = identity(a), identity(b)
        assert pa != pb
        names = [f"credential-{uuid.uuid4().hex}" for _ in (a, b)]

        def volume(project, role):
            name = ensure_volume(project, role)
            stack.callback(docker, "volume", "rm", name)
            return name

        def start(*args):
            cid = docker("run", "-d", *args)
            stack.callback(docker, "rm", "-f", cid)
            return cid

        def connect(root, package=None):
            client = Client(root, package)
            stack.callback(client.close)
            return client

        volumes = [volume(p, "profile") for p in (pa, pb)]
        for root, vol, marker in zip((a, b), volumes, names):
            docker(
                "run",
                "--rm",
                "--name",
                container_name(root, identity(root), "seed"),
                "--network",
                "none",
                "--volume",
                vol + ":/home/agent",
                "--entrypoint",
                "sh",
                image,
                "-c",
                'mkdir -p /home/agent/.gemini; echo synthetic > "/home/agent/.gemini/$1"',
                "seed",
                marker,
            )

        def inspect_profile(index):
            root = (a, b)[index]
            docker(
                "run",
                "--rm",
                "--name",
                container_name(root, identity(root), "check"),
                "--network",
                "none",
                "--volume",
                volumes[index] + ":/home/agent:ro",
                "--entrypoint",
                "sh",
                image,
                "-c",
                'test -r "/home/agent/.gemini/$1" && test ! -e "/home/agent/.gemini/$2"',
                "check",
                names[index],
                names[1 - index],
            )

        inspect_profile(0)
        inspect_profile(1)
        for path in [a, b]:
            path.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        (a / ".gitignore").write_text(".cache/\n.cue-plugin/\n.codex/\n.agents/\n")
        (a / "target.py").write_text("def answer():\n    return 42\n")
        probe = """from pathlib import Path
import os
from target import answer
assert os.getuid()==65534
assert not Path('/var/run/docker.sock').exists() and not Path('/state').exists()
assert not Path('/sys/class/net/eth0').exists()
for name in NAMES:
    try:
        (Path('/home/agent/.gemini')/name).read_bytes()
    except (PermissionError,FileNotFoundError):
        pass
    else:
        raise AssertionError('private login visible')
Path('.cache').mkdir(exist_ok=True)
Path('.cache/report').write_text('local')
print('both account reads denied, no engine, offline')
assert answer()==42, f'expected 42, got {answer()}'
""".replace(
            "NAMES", repr(names)
        )
        (a / "test_target.py").write_text(probe)
        (a / "obsolete.bin").write_bytes(b"\x00old")
        git = lambda *args: subprocess.run(
            [
                "git",
                "-C",
                str(a),
                "-c",
                "core.hooksPath=" + str(scratch / "empty"),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=f@invalid",
                *args,
            ],
            check=True,
            capture_output=True,
        ).stdout
        git("add", ".")
        git("commit", "-qm", "fixture baseline")
        (a / "target.py").write_text("def answer():\n    return 17\n")
        (a / "mine.txt").write_text("staged by user\n")
        git("add", "mine.txt")
        (a / "mine.txt").write_text("also unstaged\n")
        index = (a / ".git/index").read_bytes()
        for path in (a, b):
            start(
                "--network",
                "none",
                "--name",
                container_name(path, identity(path), "fixture"),
                "--volume",
                str(path) + ":/project",
                "--entrypoint",
                "sleep",
                image,
                "infinity",
            )
        state = volume(pa, "state")
        cfg = dict(
            project=pa,
            target=targets(a)[0],
            test=["python", "test_target.py"],
            slots=4,
            network="fixture-pending-network",
            signer="fixture-unusable",
            provider=fake,
            provider_offline=True,
        )
        service = start(
            "--network",
            "none",
            "--name",
            container_name(a, pa, "service"),
            "--label",
            "io.cue.project=" + pa,
            "--label",
            "io.cue.role=service",
            "--tmpfs",
            "/tmp:mode=1777,size=256m",
            "--volume",
            "/var/run/docker.sock:/var/run/docker.sock",
            "--volume",
            state + ":/state",
            "--volume",
            str(a) + ":/workspace",
            "--env",
            "CUE_CONFIG=" + json.dumps(cfg),
            fault_image,
        )

        # Remove any outstanding test containers on assertion failure before releasing their volumes.
        def retire_owned():
            for cid in docker(
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=io.cue.project=" + pa,
                "--filter",
                "label=io.cue.role=temporary",
            ).split():
                docker("rm", "-f", cid)

        stack.callback(retire_owned)
        install_package(a, pa)
        c = connect(a)
        expected_tools = {"info", "consult", "delegate", "await_result", "models", "list", "status", "wait",
                          "result", "cancel", "decision", "patch"}
        assert {t["name"] for t in c.ask("tools/list", {})["tools"]} == expected_tools
        other = subprocess.run(["node", str(a / "plugins/cue-antigravity/bridge.mts")],
                               cwd=b, input="", capture_output=True, text=True)
        assert other.returncode and "Pacote legado fora" in other.stderr

        def submit(title, scope="investigate", **args):
            args.setdefault("required_evidence", ["git", "test"])
            return c.call(
                "delegate", key=title, scope=scope, goal=title, expected="fixture evidence", **args
            )["task"]

        def provider(tid):
            name = container_name(a, pa, "provider") + "-" + tid
            return docker("ps", "-q", "--filter", "name=^/" + name + "$")

        def release(tid):
            docker("exec", eventually(lambda: provider(tid)), "touch", "/tmp/release")

        def final(tid):
            s = c.wait(tid)
            result = c.call("result", task=tid)["result"]
            assert s["state"] == "completed", result
            assert (
                result["task"] == tid
                and tid in result["report"]
                and "WRONG-SESSION" not in result["report"]
            )
            return result

        check_account_isolation(check_reverse_delivery(c, submit, final, release))
        if codex:
            detached = run_host(codex, a, b, detach=True)
            # run_host has now terminated its whole app-server tree. Release the worker only afterwards.
            release(detached)
            completed = final(detached)
            assert run_host(codex, a, b, task=detached)["result"] == completed
            print(
                "PASS task finished after closing the desktop host; a new host collected the same result",
                flush=True,
            )

        state_b = volume(pb, "state")
        start(
            "--network", "none", "--name", container_name(b, pb, "service"),
            "--label", "io.cue.project=" + pb, "--label", "io.cue.role=service",
            "--tmpfs", "/tmp:mode=1777,size=256m", "--volume", b.as_posix() + ":/workspace",
            "--volume", state_b + ":/state", "--volume", "/var/run/docker.sock:/var/run/docker.sock",
            "--env", "CUE_CONFIG=" + json.dumps({**cfg, "project": pb, "target": targets(b)[0]}),
            image,
        )
        install_package(b, pb)
        installed_b = connect(b)
        assert {t["name"] for t in installed_b.ask("tools/list", {})["tools"]} == expected_tools
        assert installed_b.call("list") == []
        try:
            installed_b.call("result", task=c.call("list")[0]["task"])
        except RuntimeError as exc:
            assert "desconhecida" in str(exc)
        else:
            raise AssertionError("B aceitou o ID de uma tarefa de A")
        print(
            "PASS independent installation in B, private profile and refusal of A task ID", flush=True
        )

        held = [submit("hold-slot-" + str(i)) for i in range(4)]
        fifth = submit("queued-fifth")
        assert c.call("status", task=fifth)["state"] == "queued"
        assert c.call("cancel", task=fifth)["state"] == "cancelled" and not provider(fifth)
        # One execution survives disconnection of the MCP client.
        c.close()
        for tid in held:
            release(tid)
        c = connect(a)
        for tid in held:
            final(tid)
        print("PASS four concurrent tasks, fifth queued, cancellation, bridge reconnect", flush=True)

        patch_task = submit("patch-correct", "propose")
        rr = final(patch_task)
        assert [t["exit"] for t in rr["tests"]] == [0]
        pid = rr["proposal"]
        eventually(lambda: c.call("status", task=patch_task)["cleanup"] == "clean")
        assert not (a / ".cache").exists() and (a / "mine.txt").read_text() == "also unstaged\n"
        continued = submit("continuation", "investigate", previous=patch_task)
        cr = final(continued)
        assert cr["session"] == rr["session"] and cr["tests"][0]["exit"] == 0
        original = (a / "target.py").read_bytes()
        (a / "target.py").write_text("def answer():\n    return 99  # concurrently edited by user\n")
        conflict = c.call("patch", task=patch_task, id=pid, action="apply")
        assert conflict["state"] == "conflict" and "return 99" in (a / "target.py").read_text()

        pending = submit("permission-blocked", test_network=True)
        s = c.wait(pending, terminal=("waiting", "failed"))
        assert s["state"] == "waiting", s
        try:
            c.call("decision", id=s["approval"]["id"], decision="allow", signature="model-generated")
        except RuntimeError:
            pass
        else:
            raise AssertionError("unsigned operation accepted")
        assert c.call("status", task=pending)["state"] == "waiting"

        def guest_test(flag, path):
            return (
                subprocess.run(
                    ["docker", "exec", service, "test", flag, path], capture_output=True
                ).returncode
                == 0
            )

        def restart():
            docker("kill", service)
            docker("start", service)
            eventually(lambda: guest_test("-S", "/tmp/cue.sock"))

        restart()
        assert c.wait(pending)["state"] == "uncertain"
        eventually(lambda: c.call("status", task=pending)["cleanup"] == "clean")
        assert c.call("patch", task=patch_task, id=pid, action="inspect")["state"] == "pending"
        assert "return 99" in (a / "target.py").read_text()
        (a / "target.py").write_bytes(original)

        cleaning = submit("hold-cleanup")
        docker("exec", service, "touch", "/tmp/arm-cleanup-" + cleaning)
        release(cleaning)
        eventually(lambda: guest_test("-f", "/tmp/reached-cleanup-" + cleaning))
        restart()
        assert final(cleaning)["report"].startswith("fixture hold-cleanup")
        eventually(lambda: c.call("status", task=cleaning)["cleanup"] == "clean")
        assert c.call("patch", task=patch_task, id=pid, action="inspect")["state"] == "pending"
        print(
            "PASS actual service kill during cleanup; persisted result, profiles and pending patch survive",
            flush=True,
        )

        docker("exec", service, "touch", "/tmp/arm-apply-" + pid)
        with ThreadPoolExecutor(1) as executor:
            interrupted = executor.submit(c.call, "patch", task=patch_task, id=pid, action="apply")
            eventually(lambda: guest_test("-f", "/tmp/reached-apply-" + pid))
            restart()
            try:
                interrupted.result(10)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Interrupted transport reported success")
        recovery = c.call("patch", task=patch_task, id=pid, action="inspect")
        assert recovery["state"] == "interrupted" and recovery["journal"]["current"] == "target.py"
        assert (a / recovery["journal"]["backup"]).read_bytes() == original
        assert c.call("patch", task=patch_task, id=pid, action="apply")["state"] == "interrupted"
        assert c.call("patch", task=patch_task, id=pid, action="resume")["state"] == "applied"
        print(
            "PASS actual service kill during patch application; original recovered from journal, explicit resume",
            flush=True,
        )
        assert c.call("patch", task=patch_task, id=pid, action="apply")["state"] == "applied"
        assert (a / "target.py").read_text() == "def answer():\n    return 42\n"
        assert (a / "new.bin").read_bytes() == b"\x00\xff\x01" and not (a / "obsolete.bin").exists()
        assert index == (a / ".git/index").read_bytes()
        assert not docker(
            "ps",
            "-aq",
            "--filter",
            "label=io.cue.project=" + pa,
            "--filter",
            "label=io.cue.role=temporary",
        )
        assert not (a / ".cache").exists() and not list(a.rglob(".cue-backup-*"))
        inspect_profile(0)
        inspect_profile(1)
        print(
            "PASS proposal survives cleanup and service kill, human conflict, index, continuation and idempotent apply",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="app-server empacotado no Codex desktop")
    parser.add_argument("--image", default="cue-service:local")
    opts = parser.parse_args()
    check(opts.codex, opts.image)
