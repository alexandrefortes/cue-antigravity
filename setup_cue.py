"""Install the Cue personal plugin and manage isolated project runtimes. Python 3.11+."""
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


def ensure_volume(project, role, *, personal=False):
    name = f"cue-{project}-{role}"
    docker(
        "volume",
        "create",
        "--label",
        f"io.cue.project={project}",
        "--label",
        f"io.cue.role={role}",
        *(["--label", "io.cue.installation=personal"] if personal else []),
        name,
    )
    return verify_volume(project, role, personal=personal)


def verify_volume(project, role, *, personal=False):
    name = f"cue-{project}-{role}"
    stored = json.loads(docker("volume", "inspect", name))[0]
    labels = stored["Labels"] or {}
    expected = {"io.cue.project": project, "io.cue.role": role}
    if personal:
        expected["io.cue.installation"] = "personal"
    if (
        labels != expected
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
    project = cfg.get("runtime_id", cfg["project"])
    if cfg.get("personal"):
        home = ensure_volume(project, "profile", personal=True)
        # Populate the checkout's private HOME from its provider image before importing login.
        docker("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--volume", home + ":/home/agent",
               "--entrypoint", "/bin/true", cfg["provider"])
    labels = (["--label", "io.cue.installation=personal", "--label", "io.cue.checkout=" + cfg["project"]]
              if cfg.get("personal") else [])
    return docker(
        "run", "-d", "--name", container_name(root, project, "service"), "--restart", "unless-stopped",
        "--tmpfs", "/tmp:mode=1777,size=256m", "--network", "none",
        "--label", "io.cue.project=" + project, "--label", "io.cue.role=service", *labels,
        "--volume", "/var/run/docker.sock:/var/run/docker.sock",
        "--volume", ensure_volume(project, "state", personal=bool(cfg.get("personal"))) + ":/state",
        "--volume", str(root) + ":/workspace",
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


def stop_idle(info, project, *, storage=None):
    cid = info["Id"]
    args = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--volume",
            f"cue-{storage or project}-state:/state", "--entrypoint", "python", info["Image"], "-c",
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
           "import cue; from cue.workspace import allowed; from pathlib import Path; "
           f"assert getattr(cue, '__version__', None) == {__version__!r}, 'reconstrua a imagem do Cue {__version__}'; "
           "assert not allowed('plugins/cue-antigravity/bridge.mts'), 'reconstrua a imagem do Cue'; "
           "assert Path('/opt/cue/provider/seccomp.json').is_file(), 'perfil seccomp da imagem ausente'")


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


def decide(project, task, identity_file, *, cid=None):
    from cue.store import dump

    cid = cid or service_id(project)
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
    from cue import runtime
    from cue.personal import install_personal, profile_path, uninstall_personal

    parser = argparse.ArgumentParser(description="Cue Antigravity no marketplace pessoal do Codex.")
    parser.add_argument("action", choices=["build", "install", "upgrade", "refresh-plugin", "uninstall",
                                           "targets", "configure", "login", "import-login", "decide", "runtime",
                                           "inventory-legacy", "migrate-legacy"])
    parser.add_argument("--profile", type=Path, help="perfil pessoal do Codex (padrão: CODEX_HOME)")
    parser.add_argument("--root", type=Path, help="checkout para configurar, consultar ou migrar")
    parser.add_argument("--container")
    parser.add_argument("--directory")
    parser.add_argument("--test-json", help="argv do teste particular deste checkout")
    parser.add_argument("--exclude-path", action="append", default=[], help="exclusão relativa ao checkout")
    parser.add_argument("--signer", type=Path)
    parser.add_argument("--network")
    parser.add_argument("--slots", type=int)
    parser.add_argument("--codex", help="executável do Codex Desktop")
    parser.add_argument("--service-image", default="cue-service:local")
    parser.add_argument("--provider-image", default="cue-antigravity:local")
    parser.add_argument("--task")
    parser.add_argument("--identity-file", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        for target, tag in (("service", args.service_image), ("provider", args.provider_image)):
            subprocess.run(["docker", "build", "--target", target, "-t", tag, str(SOURCE)], check=True)
        return
    profile = args.profile.expanduser().resolve() if args.profile else profile_path()
    if args.action in ("install", "upgrade", "refresh-plugin"):
        configure = any((args.test_json, args.exclude_path, args.container, args.directory,
                         args.signer, args.network, args.slots is not None))
        if configure and not args.root:
            parser.error("Informe --root ao configurar preferências de um checkout")
        images = runtime.configure_install(profile, args.service_image, args.provider_image, publish=False)
        market = install_personal(profile, args.codex)
        runtime.publish_install(profile, images)
        print("Marketplace pessoal:", market)
        if configure:
            runtime.configure_checkout(profile, args.root.resolve(strict=True), args)
        return
    if args.action == "uninstall" and args.root is None:
        for path in uninstall_personal(profile, args.codex):
            print("Arquivos personalizados preservados em", path)
        return
    if args.action in ("inventory-legacy", "migrate-legacy", "uninstall"):
        from cue.legacy_cleanup import inventory_legacy, cleanup_legacy
        roots = [args.root.resolve(strict=True)] if args.root else []
        report = (inventory_legacy(profile, roots=roots) if args.action == "inventory-legacy"
                  else cleanup_legacy(profile, roots=roots))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    if args.action == "login":
        runtime.login(profile)
        return
    root = (args.root or Path.cwd()).resolve(strict=True)
    if args.action == "import-login":
        if not args.root:
            parser.error("Indique o checkout cuja conta foi escolhida em --root")
        runtime.import_login(profile, root)
    elif args.action == "configure":
        runtime.configure_checkout(profile, root, args)
        print("Preferências pessoais:", runtime.project_settings(profile, root))
    elif args.action == "targets":
        print(json.dumps(targets(root), indent=2))
    elif args.action == "runtime":
        print(json.dumps(runtime.checkout_runtime(profile, root)))
    elif args.action == "decide":
        if not args.task or not args.identity_file or not sys.stdin.isatty():
            raise ValueError("Use um terminal interativo, --task e --identity-file")
        service = runtime.checkout_runtime(profile, root)
        decide(service["project"], args.task, args.identity_file, cid=service["service"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
