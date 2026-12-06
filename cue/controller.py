"""The privileged boundary. Only registered images and fixed resource roles reach Docker."""
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import uuid
from .names import container_name
from .antigravity import MAX_FRAME
from .workspace import readable, clean_text


def private_profile(project, *, personal=False):
    name = "cue-" + project + "-profile"
    v = json.loads(docker("volume", "inspect", name))[0]
    labels = {"io.cue.project": project, "io.cue.role": "profile"}
    if personal:
        labels["io.cue.installation"] = "personal"
    if (
        v["Name"] != name
        or v["Driver"] != "local"
        or v["Scope"] != "local"
        or v.get("Options")
        or v["Labels"] != labels
    ):
        raise ValueError("Perfil Docker não corresponde ao vínculo privado deste projeto")
    return name


def mount_source(value):
    """Docker Desktop can spell the same Windows drive as a guest or host path."""
    path = value.replace("\\", "/").rstrip("/")
    drive = re.fullmatch(r"/(?:run/desktop/mnt/host|host_mnt|mnt)/([a-zA-Z])/(.*)", path)
    if drive:
        path = drive[1] + ":/" + drive[2]
    return path.casefold() if re.match(r"^[A-Za-z]:/", path) else path


def docker(*args):
    try:
        p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Docker não respondeu") from exc
    if p.returncode:
        raise ValueError("Docker: " + clean_text(p.stderr.strip())[:500])
    return p.stdout.strip()


class UncertainExecution(RuntimeError):
    """A started command lacks a confirmed terminal container state."""


class TestPreparationError(ValueError):
    """The test container did not acknowledge the prepared command."""


def check_account_policy(home):
    # Executed by the service image in a disposable container. The only mount
    # is the account profile, read-only, and no account data is printed.
    policy = Path(home) / ".gemini/antigravity-cli/settings.json"
    try:
        if any(p.is_symlink() for p in (policy, policy.parent, policy.parent.parent)):
            raise ValueError
        with policy.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        deny = data["permissions"]["deny"]
        required = {"command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "mcp(*)"}
        if (data["agentMode"] == "plan" and data["toolPermission"] == "strict"
                and isinstance(deny, list) and required.issubset(deny)):
            return
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise ValueError("Política efetiva da CLI diverge da política de ferramentas do Cue")


def archive(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, (mode, encoded) in files.items():
            if not readable(name):
                raise ValueError("Caminho fora do snapshot")
            data = base64.b64decode(encoded, validate=True)
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(data), mode
            tar.addfile(member, io.BytesIO(data))
    return stream.getvalue()


class Controller:
    def __init__(self, cfg):
        self.cfg = cfg
        self.project = cfg.get("runtime_id", cfg["project"])
        if not re.fullmatch("[a-f0-9]{24}", self.project):
            raise ValueError("Identidade inválida")

    def verify_binding(self):
        info = json.loads(docker("inspect", "--type", "container", os.environ["HOSTNAME"]))[0]
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        workspace, state = mounts.get("/workspace", {}), mounts.get("/state", {})
        labels = info["Config"].get("Labels") or {}
        if (labels.get("io.cue.project") != self.project or labels.get("io.cue.role") != "service"
                or workspace.get("Type") != "bind"
                or mount_source(workspace.get("Source", "")) != mount_source(self.cfg["target"]["source"])
                or state.get("Type") != "volume" or state.get("Name") != f"cue-{self.project}-state"):
            raise ValueError("O serviço, a montagem do workspace e o volume de estado divergem do vínculo")

    def target(self):
        t = self.cfg["target"]
        if self.cfg.get("personal") and not t.get("container"):
            # Project reads use the checkout already verified by verify_binding.
            return os.environ["HOSTNAME"]
        if t["compose"] and t["service"]:
            candidates = docker(
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + t["compose"],
                "--filter",
                "label=com.docker.compose.service=" + t["service"],
            ).split()
        else:
            candidates = docker(
                "ps", "-q", "--filter", "name=^/" + re.escape(t["container"]) + "$"
            ).split()
        matches = []
        for c in json.loads(docker("inspect", *candidates)) if candidates else []:
            if c["Image"] == t["image"] and any(
                m["Type"] == "bind"
                and mount_source(m["Source"]) == mount_source(t["source"])
                and m["Destination"] == t["directory"]
                for m in c["Mounts"]
            ):
                matches.append(c["Id"])
        if len(matches) != 1:
            raise ValueError("Workspace Docker parado, recriado com outra imagem/montagem ou ambíguo")
        return matches[0]

    def labels(self, task):
        if not re.fullmatch("[a-f0-9]{32}", task):
            raise ValueError("ID inválido")
        return {"io.cue.project": self.project, "io.cue.task": task, "io.cue.role": "temporary"}

    def provider_home(self):
        return private_profile(self.project, personal=bool(self.cfg.get("personal")))

    def sync_login(self, phase):
        if self.cfg.get("personal"):
            account = private_profile(self.cfg["account"], personal=True)
            image = docker("inspect", "--type", "container", "--format", "{{.Image}}", os.environ["HOSTNAME"])
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image) or self.cfg["account"] == self.project:
                raise ValueError("Volumes privados ou imagem de sincronização inválidos")
            docker("run", "--rm", "--read-only", "--network", "none", "--cap-drop", "ALL", "--cap-add", "CHOWN",
                   "--cap-add", "DAC_OVERRIDE", "--security-opt", "no-new-privileges", "--log-driver", "none",
                   "--volume", account + ":/account", "--volume", self.provider_home() + ":/checkout",
                   "--entrypoint", "python", image, "-B", "-m", "cue.provider_login", self.project, phase)

    def create(self, task, role, args):
        labels = self.labels(task)
        opts = [opt for k, v in labels.items() for opt in ("--label", k + "=" + v)]
        name = container_name(self.cfg["target"]["source"], self.project, role) + "-" + task
        if role == "test":
            name += "-" + uuid.uuid4().hex
        return docker(
            "create",
            "-i",
            "--name",
            name,
            *opts,
            "--log-driver",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--pids-limit",
            "180",
            "--memory",
            "1g",
            "--tmpfs",
            "/tmp:size=256m",
            *args,
        )

    def remove(self, task, cid):
        labels = self.labels(task)
        c = json.loads(docker("inspect", "--type", "container", cid))[0]
        target = self.cfg["target"]
        name = c["Name"].removeprefix("/")
        legacy = f"cue-{self.project}-{task}-"
        provider = container_name(target["source"], self.project, "provider") + "-" + task
        test = container_name(target["source"], self.project, "test") + "-" + task
        if name in (provider, legacy + "provider"):
            expected = self.cfg["provider"]
        elif re.fullmatch(rf"(?:{test}|{legacy}test)(?:-[a-f0-9]{{32}})?", name):
            expected = target["image"]
        else:
            raise ValueError("Nome de contêiner não corresponde à tarefa")
        if (
            c["Id"] != cid
            or expected != c["Image"]
            or any((c["Config"]["Labels"] or {}).get(k) != v for k, v in labels.items())
        ):
            raise ValueError("Recurso pertence a outra execução")
        docker("rm", "-f", cid)

    def cleanup(self, task):
        opts = [
            arg for k, v in self.labels(task).items() for arg in ("--filter", "label=" + k + "=" + v)
        ]
        for cid in docker("ps", "-aq", "--no-trunc", *opts).split():
            self.remove(task, cid)
        self.sync_login("finish")
        directory = self.task_directory(task)
        if directory.exists():
            shutil.rmtree(directory)

    def task_directory(self, task):
        self.labels(task)
        return Path("/state/workspaces") / task

    def state_mount(self, source, destination, *, readonly=True):
        relative = source.relative_to("/state").as_posix()
        return ("type=volume,src=cue-" + self.project + "-state,dst=" + destination +
                ",volume-subpath=" + relative + (",readonly" if readonly else ""))

    def settings_mount(self, task, mode):
        dirpath = self.task_directory(task)
        dirpath.mkdir(parents=True, exist_ok=True, mode=0o755)
        source = Path(__file__).resolve().parents[1] / "provider"
        settings = json.loads((source / ("settings.json" if mode == "text_only"
                                         else "project-settings.json")).read_text(encoding="utf-8"))
        if mode == "investigate":
            settings["permissions"]["deny"].append("write_file(*)")
        elif mode == "develop":
            settings["permissions"]["allow"].append("write_file(/project)")
            settings["permissions"]["deny"].extend(
                "write_file(/project/" + name + ")" for name in (".git", ".agents", ".codex")
            )
        policy = dirpath / "settings.json"
        policy.write_text(json.dumps(settings), encoding="utf-8")
        policy.chmod(0o644)
        return self.state_mount(policy, "/home/agent/.gemini/antigravity-cli/settings.json")

    def models(self):
        self.sync_login("prepare")
        try:
            raw = self.models_output()
        finally:
            self.sync_login("finish")
        models = {}
        for line in raw.splitlines():
            model, sep, label = line.partition("\t")
            if not sep or not re.fullmatch(r"[\w.-]+", model):
                continue
            level = re.search(r" \((low|medium|high|xhigh|max)\)$", label, re.I)
            effort = level[1].lower() if level else None
            if effort and model.endswith("-" + effort):
                model = model.removesuffix("-" + effort)
                label = label[:level.start()]
            else:
                effort = None
            row = models.setdefault(model, {"model": model, "name": label, "efforts": []})
            if effort and effort not in row["efforts"]:
                row["efforts"].append(effort)
        if not models:
            raise ValueError("A CLI não forneceu um catálogo de modelos reconhecível")
        return list(models.values())

    def models_output(self):
        # The catalog shares the ACP session's project-private HOME.
        return docker(
            "run", "--rm", "--name", container_name(self.cfg["target"]["source"], self.project, "models")
            + "-" + uuid.uuid4().hex, "--label", "io.cue.project=" + self.project,
            "--label", "io.cue.role=catalog", "--read-only", "--tmpfs", "/tmp:mode=1777,size=64m",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-driver", "none",
            "--pids-limit", "180", "--memory", "1g", "--volume", self.provider_home()
            + ":/home/agent", self.cfg["provider"], "models",
        )

    def start_provider(self, task, project, mode):
        self.sync_login("prepare")
        mounts = ["--volume", self.provider_home() + ":/home/agent",
                  "--mount", self.settings_mount(task, mode)]
        if self.cfg.get("provider_offline"):
            mounts.extend(("--network", "none", "--env", "CUE_FIXTURE_TASK=" + task))
        if project:
            development = mode == "develop"
            mounts.extend(("--workdir", "/project", "--mount",
                           self.state_mount(project, "/project", readonly=not development)))
            if development:
                # Keep Git metadata and host instructions immutable even in the
                # editable copy. The parent checkout has no mount in this container.
                for name in (".git", ".agents", ".codex"):
                    path = project / name
                    path.mkdir(exist_ok=True)
                    mounts.extend(("--mount", self.state_mount(path, "/project/" + name)))
            mounts.extend(("--security-opt", "seccomp=/opt/cue/provider/seccomp.json"))
        return self.create(
            task, "provider", [
                *mounts, self.cfg["provider"], "acp",
                "--include-default-customizations=false",
                "--disable-telemetry", "--cli_log_file=/dev/null",
                *(["--sandbox"] if project else []),
            ],
        )

    async def provider(self, task, project=None, mode="text_only"):
        setup = asyncio.create_task(asyncio.to_thread(self.start_provider, task, project, mode))
        try:
            cid = await asyncio.shield(setup)
        except asyncio.CancelledError:
            await asyncio.gather(setup, return_exceptions=True)
            raise
        return await asyncio.create_subprocess_exec(
            "docker",
            "start",
            "-ai",
            cid,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_FRAME,
        )

    def seal_provider(self, task):
        name = container_name(self.cfg["target"]["source"], self.project, "provider") + "-" + task
        cid = docker("inspect", "--type", "container", "--format", "{{.Id}}", name)
        self.remove(task, cid)

    async def test(self, task, files, network=False):
        self.target()
        net = self.cfg.get("network") if network else "none"
        if not net:
            raise ValueError("Rede de testes não cadastrada")
        if network:
            details = json.loads(docker("network", "inspect", net))[0]
            if details["Id"] != self.cfg.get("network_id") or details["Driver"] != "bridge":
                raise ValueError("A rede cadastrada mudou desde a instalação")
        command = self.cfg["test"]
        ready = "cue-test-" + uuid.uuid4().hex
        cid = self.create(
            task,
            "test",
            [
                "--network",
                self.cfg["network_id"] if network else net,
                "--user",
                "65534:65534",
                "--env",
                "HOME=/tmp",
                "--tmpfs",
                "/work:exec,size=128m,mode=1777",
                "--workdir",
                "/work",
                "--entrypoint",
                "/bin/sh",
                self.cfg["target"]["image"],
                "-c",
                'tar -xf - && command -v "$2" >/dev/null || exit 125; printf "%s\\n" "$1"; shift; exec "$@"',
                "cue-test",
                ready,
                *command,
            ],
        )
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker",
                "start",
                "-ai",
                cid,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )

            async def output():
                marker = (ready + "\n").encode()
                first = await proc.stdout.readexactly(len(marker))
                if first != marker:
                    raise TestPreparationError("Preparação da cópia ou do comando de teste falhou")
                beginning, end = bytearray(), bytearray()
                size = 0
                while chunk := await proc.stdout.read(65536):
                    size += len(chunk)
                    take = min(8000 - len(beginning), len(chunk))
                    beginning.extend(chunk[:take])
                    end.extend(chunk[take:])
                    del end[:max(0, len(end) - 24000)]
                truncated = size > 32000
                sep = b"\n[... output truncated ...]\n" if truncated else b""
                return clean_text((beginning + sep + end).decode(errors="replace")), truncated

            async def feed():
                try:
                    proc.stdin.write(archive(files))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()

            async with asyncio.timeout(180):
                _, (log, truncated) = await asyncio.gather(feed(), output())
                code = await proc.wait()
            state = json.loads(docker("inspect", "--format", "{{json .State}}", cid))
            if state["Status"] != "exited" or state["Error"] or state["ExitCode"] != code:
                raise UncertainExecution("Docker não confirmou o término do teste")
            return {"argv": command, "network": net, "exit": code, "output": log,
                    "truncated": truncated}
        except asyncio.IncompleteReadError as exc:
            raise TestPreparationError("Preparação incompleta. Comando de teste sem início confirmado") from exc
        except TestPreparationError:
            raise
        except (ValueError, OSError, TimeoutError) as exc:
            raise UncertainExecution("Teste iniciado sem confirmação de término: " + str(exc)) from exc
        finally:
            try:
                self.remove(task, cid)
            except (ValueError, OSError, TimeoutError):
                pass  # Terminal cleanup retries using the task labels, independently of the result.
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()
