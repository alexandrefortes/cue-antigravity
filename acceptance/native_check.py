"""Run the official agy client with a loopback model on a disposable project."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import uuid
from fixture import ROOT, prepare
from cue.names import container_name
from setup_cue import docker, ensure_volume, identity, install_package, targets
from codex_host import run as host
from mcp import Client


def check(binary, service_image="cue-service:local"):
    parent = ROOT / ".cue-acceptance"
    parent.mkdir(exist_ok=True)
    with ExitStack() as stack:
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=parent)))
        tag = "cue-acceptance/native:" + uuid.uuid4().hex
        native = docker("build", "-q", "-t", tag, str(ROOT / "acceptance/native")).splitlines()[-1]
        stack.callback(docker, "image", "rm", tag)
        image = docker("image", "inspect", "--format", "{{.Id}}", service_image)
        a = prepare("A", scratch)
        stack.callback(docker, "rm", "-f", container_name(a, identity(a), "demo"))
        b = prepare("B", scratch)
        stack.callback(docker, "rm", "-f", container_name(b, identity(b), "demo"))
        project = identity(a)
        for role in ["state", "profile"]:
            stack.callback(docker, "volume", "rm", ensure_volume(project, role))
        cfg = dict(
            project=project,
            target=targets(a)[0],
            test=["python", "test_target.py"],
            slots=4,
            network=None,
            signer="",
            provider=native,
        )
        service = docker(
            "run",
            "-d",
            "--name",
            container_name(a, project, "service"),
            "--network",
            "none",
            "--label",
            "io.cue.project=" + project,
            "--label",
            "io.cue.role=service",
            "--tmpfs",
            "/tmp:mode=1777,size=256m",
            "--volume",
            "/var/run/docker.sock:/var/run/docker.sock",
            "--volume",
            "cue-" + project + "-state:/state",
            "--volume",
            str(a) + ":/workspace",
            "--env",
            "CUE_CONFIG=" + json.dumps(cfg),
            image,
        )

        def cleanup():
            docker("rm", "-f", service)
            for cid in docker(
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=io.cue.project=" + project,
                "--filter",
                "label=io.cue.role=temporary",
            ).split():
                docker("rm", "-f", cid)

        stack.callback(cleanup)
        install_package(a, project)
        if binary:
            host(binary, a, b, investigate=True, compact=True)
        else:
            c = Client(a)
            stack.callback(c.close)
            t = c.call(
                "delegate",
                key="native",
                scope="investigate",
                goal="Investigue o teste",
                expected="parecer",
            )["task"]
            c.wait(t, seconds=180)
            reply = c.call("result", task=t)
            print(json.dumps(reply, ensure_ascii=False), flush=True)
            assert reply["state"] == "completed"
            assert "got 17" in reply["result"]["tests"][0]["output"]
        assert not (a / ".cache").exists()
        assert "return 17" in (a / "target.py").read_text()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="executável app/resources/codex.exe do desktop")
    parser.add_argument("--image", default="cue-service:local")
    opts = parser.parse_args()
    check(opts.codex, opts.image)
