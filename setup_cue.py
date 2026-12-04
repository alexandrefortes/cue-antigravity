"""Install the local package and register a single Docker workspace. Python 3.11+."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from cue import __version__
from cue.installation import (install_lock, install_package, install_package_locked,
                              locate, uninstall_package_locked)
from cue.names import container_name
from cue.workspace import valid_relative_path

SOURCE = Path(__file__).resolve().parent


def docker(*args, check=True):
    p = subprocess.run(
        ["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and p.returncode:
        raise ValueError(p.stderr.strip() or "Docker indisponível")
    return p.stdout.strip()


def identity(root):
    name = os.path.normcase(str(root.resolve())).replace("\\", "/")
    return hashlib.sha256(name.encode()).hexdigest()[:24]


def host_path(value):
    value = value.replace("\\", "/").rstrip("/")
    match = re.match(r"^/(?:run/desktop/mnt/host|host_mnt|mnt)/([a-zA-Z])/(.*)", value)
    if match:
        value = match[1] + ":/" + match[2]
    return value.casefold() if os.name == "nt" else value


def check_global_activation(b):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    config = home / "config.toml"
    key = b["package"] + "@" + b["marketplace"]
    if config.is_file():
        global_plugins = tomllib.loads(config.read_text(encoding="utf-8-sig")).get("plugins", {})
        if global_plugins.get(key, {}).get("enabled") is True:
            raise ValueError(f"Ativação global de {key} em {config}; desabilite-a para usar a ativação por projeto.")


def reconcile(binary, root):
    """Ask the Desktop to discover and reconcile the repo catalog, without a user-scope install."""
    with subprocess.Popen([binary, "app-server", "--stdio"], cwd=root, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf8") as proc:
        def send(msg):
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def call(seq, method, params):
            send({"id": seq, "method": method, "params": params})
            for line in proc.stdout:
                reply = json.loads(line)
                if "id" in reply and "method" in reply:
                    raise ValueError(f"O host requer uma decisão para {reply['method']}")
                if reply.get("id") == seq:
                    if "error" in reply:
                        raise ValueError(str(reply["error"]))
                    return
            raise ValueError("O app-server encerrou durante a reconciliação")

        try:
            call(1, "initialize", {"clientInfo": {"name": "cue-installer", "version": __version__},
                                   "capabilities": {"experimentalApi": True}})
            send({"method": "initialized", "params": {}})
            call(2, "plugin/list", {"cwds": [str(root)]})
            call(3, "plugin/reconcile", {"reason": "project-scoped Cue install"})
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()


def targets(root):
    ids = docker("ps", "-q", "--no-trunc").split()
    if not ids:
        return []
    result = []
    # A disposable container can exit and be removed between ps and inspect.
    # Docker still returns valid JSON for all surviving IDs in this batch.
    inspected = subprocess.run(["docker", "inspect", "--type", "container", *ids],
                               capture_output=True, text=True, encoding="utf8", errors="replace")
    if inspected.returncode:
        missing = {f"Error: No such {kind}: {cid}" for cid in ids for kind in ("container", "object")}
        messages = inspected.stderr.strip().splitlines()
        if not messages or any(line not in missing for line in messages):
            raise ValueError(inspected.stderr.strip() or "Falha ao consultar os alvos Docker")
    for c in json.loads(inspected.stdout):
        labels = c["Config"]["Labels"] or {}
        if "io.cue.project" in labels:
            continue
        for m in c["Mounts"]:
            if m["Type"] == "bind" and host_path(m["Source"]) == host_path(str(root)):
                result.append(
                    {
                        "container": c["Name"].lstrip("/"),
                        "source": m["Source"],
                        "directory": m["Destination"],
                        "image": c["Image"],
                        "compose": labels.get("com.docker.compose.project"),
                        "service": labels.get("com.docker.compose.service"),
                    }
                )
    return result


def ensure_volume(project, role):
    name = f"cue-{project}-{role}"
    docker(
        "volume",
        "create",
        "--label",
        f"io.cue.project={project}",
        "--label",
        f"io.cue.role={role}",
        name,
    )
    return verify_volume(project, role)


def verify_volume(project, role):
    name = f"cue-{project}-{role}"
    stored = json.loads(docker("volume", "inspect", name))[0]
    labels = stored["Labels"] or {}
    if (
        labels != {"io.cue.project": project, "io.cue.role": role}
        or stored["Name"] != name
        or stored["Driver"] != "local"
        or stored["Scope"] != "local"
        or stored.get("Options")
    ):
        raise ValueError("Nome de volume ocupado por outro recurso")
    return name


def service_id(project):
    rows = docker(
        "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}} {{.State}}",
        "--filter", "label=io.cue.project=" + project,
        "--filter", "label=io.cue.role=service",
    ).splitlines()
    ids = [cid for cid, name, state in (r.split() for r in rows)
           if not (state == "exited" and name == f"cue-rollback-{project}-{cid[:12]}")]
    if len(ids) > 1:
        raise ValueError("Mais de um serviço cue tem a identidade deste projeto")
    return ids[0] if ids else None


def start_service(root, cfg, image):
    project = cfg["project"]
    return docker(
        "run", "-d", "--name", container_name(root, project, "service"), "--restart", "unless-stopped",
        "--tmpfs", "/tmp:mode=1777,size=256m", "--network", "none",
        "--label", "io.cue.project=" + project, "--label", "io.cue.role=service",
        "--volume", "/var/run/docker.sock:/var/run/docker.sock",
        "--volume", ensure_volume(project, "state") + ":/state", "--volume", str(root) + ":/workspace",
        "--env", "CUE_CONFIG=" + json.dumps(cfg), image,
    )


def verify_service(root, project, cid):
    info = json.loads(docker("inspect", cid))[0]
    cfg = json.loads(next(e[11:] for e in info["Config"]["Env"] if e.startswith("CUE_CONFIG=")))
    mounts = {m["Destination"]: m for m in info["Mounts"]}
    workspace, state = mounts.get("/workspace", {}), mounts.get("/state", {})
    if (cfg.get("project") != project or info["Config"]["Labels"].get("io.cue.project") != project
            or info["Config"]["Labels"].get("io.cue.role") != "service"
            or workspace.get("Type") != "bind" or host_path(workspace["Source"]) != host_path(str(root))
            or state.get("Type") != "volume" or state.get("Name") != f"cue-{project}-state"):
        raise ValueError("O serviço pertence a outro workspace ou volume")
    return info, cfg


IDLE_SQL = """SELECT
    (SELECT count(*) FROM tasks WHERE state NOT IN ('completed','failed','cancelled','uncertain')
                                  OR cleanup='pending')
  + (SELECT count(*) FROM proposals WHERE state='applying')"""

# Keep the write reservation in a second process until the old service is stopped.
# No admissions or patch journal transitions can pass the check during the switch.
LOCK_HELPER = """import sqlite3, sys
with sqlite3.connect('file:/state/tasks.sqlite?mode=rw', uri=True, timeout=10) as db:
    db.execute('BEGIN IMMEDIATE')
    if db.execute('SELECT project FROM binding').fetchall() != [(sys.argv[1],)]:
        sys.exit('Volume pertence a outro projeto')
    if db.execute(sys.argv[2]).fetchone()[0]:
        sys.exit('Há tarefas, incorporação ou limpeza em andamento. Operação adiada.')
    print('idle', flush=True)
    sys.stdin.buffer.readline()
"""


def stop_idle(info, project):
    cid = info["Id"]
    args = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--volume",
            f"cue-{project}-state:/state", "--entrypoint", "python", info["Image"], "-c",
            LOCK_HELPER, project, IDLE_SQL]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as helper:
        try:
            if helper.stdout.readline().strip() != b"idle":
                raise ValueError(helper.stderr.read().decode(errors="replace").strip() or "Falha ao verificar a fila")
            if info["State"]["Running"]:
                docker("stop", "-t", "0", cid)
        finally:
            helper.stdin.close()
            helper.wait(timeout=30)


def require_policy(image):
    docker("run", "--rm", "--read-only", "--network", "none", "--entrypoint", "python", image, "-B", "-c",
           "import cue; from cue.workspace import allowed; "
           f"assert getattr(cue, '__version__', None) == {__version__!r}, 'reconstrua a imagem do Cue {__version__}'; "
           "assert not allowed('plugins/cue-antigravity/bridge.mts'), 'reconstrua a imagem do Cue'")


def ready_service(cid, project):
    import time
    probe = {"project": project, "tool": "list", "args": {}}
    for _ in range(30):
        ready = subprocess.run(["docker", "exec", "-i", cid, "python", "-m", "cue.service", "rpc"],
                               input=json.dumps(probe), capture_output=True, text=True)
        if not ready.returncode and "ok" in json.loads(ready.stdout):
            return
        time.sleep(0.2)
    raise ValueError("O novo serviço não respondeu")


def rollback_ids(project):
    rows = docker("ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}",
                  "--filter", "label=io.cue.project=" + project,
                  "--filter", "label=io.cue.role=service").splitlines()
    return [cid for cid, name in (row.split() for row in rows)
            if name == f"cue-rollback-{project}-{cid[:12]}"]


def upgrade(root, project, service_image="cue-service:local"):
    with install_lock(root):
        return upgrade_locked(root, project, service_image)


def upgrade_locked(root, project, service_image):
    # Validate the project/catalog ownership before stopping any service.
    market, b, _ = locate(root, project)
    image = docker("image", "inspect", "--format", "{{.Id}}", service_image)
    require_policy(image)
    old = service_id(project)
    recovery = False
    if not old:
        saved = rollback_ids(project)
        if not saved:
            raise ValueError("Serviço instalado não encontrado")
        # docker ps lists newest first. A loss between rename and run leaves this marker.
        old, recovery = saved[0], True
    info, cfg = verify_service(root, project, old)
    for role in ("state", "profile"):
        verify_volume(project, role)
    docker("image", "inspect", "--format", "{{.Id}}", cfg["provider"])
    if info["Image"] == image and not recovery:
        if not info["State"]["Running"]:
            docker("start", old)
        ready_service(old, project)
    else:
        stop_idle(info, project)
        name = info["Name"].lstrip("/")
        rollback = f"cue-rollback-{project}-{old[:12]}"
        new = None
        try:
            if not recovery:
                docker("rename", old, rollback)
            new = start_service(root, cfg, image)
            ready_service(new, project)
        except BaseException:
            if new:
                docker("rm", "-f", new)
            if not recovery:
                if docker("inspect", "--format", "{{.Name}}", old).lstrip("/") != name:
                    docker("rename", old, name)
                docker("start", old)
            raise
        print("Serviço anterior preservado e parado:", rollback)
    # The running service already protects the new path even if publication fails midway.
    return install_package_locked(root, project)


def uninstall(root, project):
    with install_lock(root):
        current = service_id(project)
        saved = rollback_ids(project)
        records = [verify_service(root, project, cid)[0] for cid in ([current] if current else []) + saved]
        _, b, _ = locate(root, project, removing=True, verified=bool(records))
        if b:
            check_global_activation(b)
        if any(info["State"]["Running"] and info["Id"] != current for info in records):
            raise ValueError("Serviço de rollback em execução. Revise os serviços do projeto.")
        if current:
            stop_idle(records[0], project)
        uninstall_package_locked(root, project, verified=bool(records))
        for info in records:
            # No -v: state, provider profile and proposals survive reinstallation.
            docker("rm", info["Id"])


def verify_requested_settings(args, cfg):
    keys = (("container", args.container), ("directory", args.directory))
    if (any(value is not None and value != cfg["target"].get(k) for k, value in keys)
            or args.test_json and json.loads(args.test_json) != cfg["test"]
            or args.exclude_path and sorted(set(args.exclude_path)) != cfg.get("excluded_paths", [])
            or args.network and args.network != cfg.get("network")
            or args.signer and " ".join(args.signer.read_text().split()[:2]) != cfg.get("signer")
            or args.slots is not None and args.slots != cfg["slots"]):
        raise ValueError("O serviço já está associado a outra configuração. Use o alvo e o teste registrados.")


def decide(project, task, identity_file):
    from cue.store import dump

    cid = service_id(project)
    if not cid:
        raise ValueError("Serviço cue não encontrado para este projeto")

    def rpc(tool, args):
        payload = {"project": project, "tool": tool, "args": args}
        result = subprocess.run(
            ["docker", "exec", "-i", cid, "python", "-m", "cue.service", "rpc"],
            input=dump(payload).encode() + b"\n",
            capture_output=True,
            check=True,
        )
        reply = json.loads(result.stdout)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["ok"]

    approval = rpc("status", {"task": task})["approval"]
    if not approval:
        raise ValueError("A tarefa não tem operação pendente")
    print(json.dumps(approval, ensure_ascii=False, indent=2))
    decision = input("Digite allow ou deny para assinar esta decisão: ").strip()
    if decision not in ("allow", "deny"):
        raise ValueError("Decisão cancelada")
    packet = dump({"request": approval, "decision": decision}).encode()
    signed = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(identity_file), "-n", "cue-operation"],
        input=packet,
        stdout=subprocess.PIPE,
        check=True,
    )
    print(
        rpc(
            "decision",
            {"id": approval["id"], "decision": decision, "signature": signed.stdout.decode()},
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["targets", "install", "upgrade", "refresh-plugin", "uninstall", "login", "build", "decide"])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--container")
    parser.add_argument("--directory")
    parser.add_argument("--test-json", help="argv do teste cadastrado")
    parser.add_argument("--exclude-path", action="append", default=[],
                        help="arquivo ou diretório fora das tarefas, relativo à raiz (repetível, sem curingas)")
    parser.add_argument("--signer", type=Path, help="chave pública SSH FIDO2 do aprovador")
    parser.add_argument("--network", help="rede Docker específica permitida mediante assinatura")
    parser.add_argument("--slots", type=int)
    parser.add_argument("--codex", help="executável do Desktop para reconciliar o catálogo na raiz")
    parser.add_argument("--service-image", default="cue-service:local", help="imagem do serviço Cue validada")
    parser.add_argument("--task", help="ID da tarefa aguardando aprovação")
    parser.add_argument("--identity-file", type=Path, help="identidade OpenSSH FIDO2 da pessoa")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    project = identity(root)
    if args.action == "build":
        for target, tag in (("service", "cue-service:local"), ("provider", "cue-antigravity:local")):
            subprocess.run(["docker", "build", "--target", target, "-t", tag, str(SOURCE)], check=True)
        return
    if not (root / ".git").is_dir():
        raise ValueError("Escolha a raiz Git do projeto")
    if args.action == "uninstall":
        uninstall(root, project)
        if args.codex:
            reconcile(args.codex, root)
        return
    if args.action in ("install", "refresh-plugin", "upgrade"):
        market, b, existing = locate(root, project)
        check_global_activation(b)
        if args.action == "upgrade" or existing:
            current = service_id(project)
            if args.action == "install" and current:
                _, cfg = verify_service(root, project, current)
                verify_requested_settings(args, cfg)
            if existing and not current and not rollback_ids(project):
                if args.action == "refresh-plugin":
                    raise ValueError("Serviço registrado ausente. Use install com o alvo do projeto.")
                if args.action == "upgrade":
                    raise ValueError("Serviço registrado ausente")
            else:
                print("Catálogo do Cue Antigravity:", upgrade(root, project, args.service_image))
                if args.codex:
                    reconcile(args.codex, root)
                return
        if args.action == "refresh-plugin":
            raise ValueError("Use install para a primeira instalação deste projeto")
    if args.action == "decide":
        if not args.task or not args.identity_file or not sys.stdin.isatty():
            raise ValueError("Use um terminal interativo, --task e --identity-file")
        decide(project, args.task, args.identity_file)
        return
    if args.action == "login":
        if docker("ps", "-aq", "--filter", "name=^/cue-" + project + "-login$"):
            raise ValueError("Já existe um login iniciado pelo instalador anterior neste projeto")
        profile = ensure_volume(project, "profile")
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name(root, project, "login"),
                "--label",
                f"io.cue.project={project}",
                "--label",
                "io.cue.role=login",
                "-it",
                "--read-only",
                "--tmpfs",
                "/tmp:mode=1777",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--log-driver",
                "none",
                "--volume",
                profile + ":/home/agent",
                "cue-antigravity:local",
                "acp",
                "--login",
                "--include-default-customizations=false",
            ],
            check=True,
        )
        return
    choices = targets(root)
    if args.action == "targets":
        print(json.dumps(choices, indent=2))
        return
    matches = [
        x
        for x in choices
        if (not args.container or x["container"] == args.container)
        and (not args.directory or x["directory"] == args.directory)
    ]
    if len(matches) != 1:
        raise ValueError("Selecione um serviço e diretório ativos: " + json.dumps(choices))
    test = json.loads(args.test_json or "null")
    if not isinstance(test, list) or not test or not all(isinstance(x, str) and x for x in test):
        raise ValueError("Cadastre o argv do teste em --test-json")
    slots = 4 if args.slots is None else args.slots
    if not 1 <= slots <= 32:
        raise ValueError("Quantidade de vagas inválida")
    signer = args.signer.read_text().strip().split()[:2] if args.signer else []
    if signer and (
        len(signer) != 2
        or signer[0] not in ("sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
    ):
        raise ValueError("Use chave pública FIDO2 com verificação de usuário")
    if args.network:
        net = json.loads(docker("network", "inspect", args.network))[0]
        if net["Driver"] != "bridge" or net["Name"] == "bridge":
            raise ValueError("Cadastre uma rede bridge dedicada")
    target = matches[0]
    image = json.loads(docker("image", "inspect", target["image"]))[0]
    if image["Config"].get("Volumes"):
        raise ValueError("Imagem do projeto declara volumes implícitos sem suporte")
    cfg = dict(
        project=project,
        target=target,
        test=test,
        slots=slots,
        signer=" ".join(signer),
        network=args.network,
        network_id=net["Id"] if args.network else None,
        provider=docker("image", "inspect", "--format", "{{.Id}}", "cue-antigravity:local"),
    )
    if args.exclude_path:
        if not all(valid_relative_path(path) for path in args.exclude_path):
            raise ValueError("Use caminhos relativos literais com / em --exclude-path")
        cfg["excluded_paths"] = sorted(set(args.exclude_path))
    require_policy(args.service_image)
    ensure_volume(project, "state")
    ensure_volume(project, "profile")
    name = container_name(root, project, "service")
    existing = service_id(project)
    service_image = docker("image", "inspect", "--format", "{{.Id}}", args.service_image)
    if existing:
        c = json.loads(docker("inspect", existing))[0]
        name = c["Name"].lstrip("/")
        if "CUE_CONFIG=" + json.dumps(cfg) not in c["Config"]["Env"] or c["Image"] != service_image:
            raise ValueError(
                "Para reassociar, conclua os turnos e remova só o contêiner de serviço "
                + name
                + "; repita install. Os volumes persistem."
            )
        docker("start", existing)
    else:
        start_service(root, cfg, service_image)
    print("Catálogo do Cue Antigravity:", install_package(root, project))
    print(name)
    if args.codex:
        reconcile(args.codex, root)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
