"""Personal installation settings and checkout-isolated Docker services."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from . import __version__
from .installation import atomic, edit, file_lock, formatted, local, read, recover_file, redirected
from .names import container_name
from .workspace import valid_relative_path
from setup_cue import (docker, ensure_volume, host_path, identity, ready_service, require_policy,
                       rollback_ids, service_id, start_service, stop_idle, verify_volume)


def profile_id(profile, role):
    return hashlib.sha256(f"cue-personal/{identity(profile)}/{role}".encode()).hexdigest()[:24]


def settings_path(profile):
    return local(profile, "cue/runtime.json")


def project_settings(profile, root):
    return local(profile, f"cue/projects/{identity(root)}.json")


def settings(profile):
    raw = read(settings_path(profile))
    if not raw:
        raise ValueError("Instale o Cue no perfil pessoal com setup_cue.py install")
    return json.loads(raw)


def image_id(name):
    value = docker("image", "inspect", "--format", "{{.Id}}", name)
    if not re.fullmatch("sha256:[a-f0-9]{64}", value):
        raise ValueError("Docker não confirmou o ID da imagem")
    return value


def configure_install(profile, service_image, provider_image, *, publish=True):
    service = image_id(service_image)
    require_policy(service)
    provider = image_id(provider_image)
    account = profile_id(profile, "account")
    ensure_volume(account, "profile", personal=True)
    data = dict(version=__version__, service_image=service, provider=provider, account=account)
    if publish:
        publish_install(profile, data)
    return data


def publish_install(profile, data):
    path = settings_path(profile)
    if read(path) != formatted(data):
        atomic(path, formatted(data))


# Only transfer the account token. ACP conversations, logs, settings and device
# identifiers belong to the source profile. Initialize defaults from the provider image.
_IMPORT_LOGIN = """
import os, stat, fcntl
from pathlib import Path
rel = Path('.gemini/antigravity-cli/antigravity-oauth-token')
src, dst = Path('/source')/rel, Path('/destination')/rel
lock = os.open('/destination', os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(lock, fcntl.LOCK_EX)
for path in (src, dst):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise SystemExit('Perfil redirecionado')
meta = src.stat()
if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= 1024*1024:
    raise SystemExit('Credencial de origem indisponível')
if dst.exists():
    if dst.read_bytes() != src.read_bytes():
        raise SystemExit('O perfil pessoal já contém outra credencial')
else:
    import tempfile
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(src.read_bytes())
        os.fchmod(f.fileno(), 0o600)
        os.fchown(f.fileno(), 10001, 10001)
    try:
        os.link(tmp, dst)
    finally:
        tmp.unlink()
"""


def import_login(profile, source_root):
    cfg = settings(profile)
    source = verify_volume(identity(source_root), "profile")
    destination = verify_volume(cfg["account"], "profile", personal=True)
    docker("run", "--rm", "--network", "none", "--read-only", "--volume", destination + ":/home/agent",
           "--entrypoint", "/bin/true", cfg["provider"])
    docker("run", "--rm", "--network", "none", "--read-only", "--volume", source + ":/source:ro",
           "--volume", destination + ":/destination", "--entrypoint", "python", cfg["service_image"], "-c", _IMPORT_LOGIN)


def login(profile):
    cfg = settings(profile)
    volume = verify_volume(cfg["account"], "profile", personal=True)
    entry = json.loads(docker("image", "inspect", "--format", "{{json .Config.Entrypoint}}", cfg["provider"]))
    if not isinstance(entry, list) or not entry or not all(isinstance(s, str) and s for s in entry):
        raise ValueError("A imagem do provedor não declara executável de login")
    subprocess.run(["docker", "run", "--rm", "-it", "--name", "cue-personal-login-" + cfg["account"],
                    "--read-only", "--tmpfs", "/tmp:mode=1777", "--cap-drop", "ALL", "--security-opt",
                    "no-new-privileges", "--log-driver", "none", "--volume", volume + ":/home/agent",
                    "--entrypoint", "flock", cfg["provider"], "--no-fork", "--exclusive", "/home/agent",
                    *entry, "acp", "--login", "--include-default-customizations=false",
                    "--disable-telemetry", "--cli_log_file=/dev/null"], check=True)


def _preferences(raw, root):
    previous = json.loads(raw or b"{}")
    if previous and host_path(previous.get("root", "")) != host_path(str(root)):
        raise ValueError("A preferência pessoal pertence a outro checkout")
    return previous


def preferences(profile, root):
    scratch = local(profile, "cue/legacy-cleanup")
    with file_lock(local(scratch, "installer.lock"), wait=True):
        path = project_settings(profile, root)
        recover_file(profile, path, scratch)
        return _preferences(read(path), root)


def configure_checkout(profile, root, args):
    from setup_cue import targets
    if not (root / ".git").is_dir() or redirected(root / ".git"):
        raise ValueError("Escolha a raiz Git do checkout")
    cfg = {"root": str(root)}
    if args.test_json:
        test = json.loads(args.test_json)
        if not isinstance(test, list) or not test or not all(isinstance(s, str) and s for s in test):
            raise ValueError("Cadastre o argv do teste em --test-json")
        matches = [t for t in targets(root) if (not args.container or t["container"] == args.container)
                   and (not args.directory or t["directory"] == args.directory)]
        if len(matches) != 1:
            raise ValueError("Selecione o contêiner e o diretório do teste entre os retornados por targets")
        if json.loads(docker("image", "inspect", matches[0]["image"]))[0]["Config"].get("Volumes"):
            raise ValueError("A imagem de teste declara volumes implícitos")
        cfg.update(test=test, target=matches[0])
    if args.exclude_path:
        if not all(valid_relative_path(path) for path in args.exclude_path):
            raise ValueError("Use caminhos relativos literais com / em --exclude-path")
        cfg["excluded_paths"] = sorted(set(args.exclude_path))
    if args.slots is not None:
        if not 1 <= args.slots <= 32:
            raise ValueError("Quantidade de vagas inválida")
        cfg["slots"] = args.slots
    if args.signer:
        key = args.signer.read_text().split()[:2]
        if len(key) != 2 or key[0] not in ("sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com"):
            raise ValueError("Use chave pública FIDO2 com verificação de usuário")
        cfg["signer"] = " ".join(key)
    if args.network:
        net = json.loads(docker("network", "inspect", args.network))[0]
        if net["Driver"] != "bridge" or net["Name"] == "bridge":
            raise ValueError("Cadastre uma rede bridge dedicada")
        cfg.update(network=args.network, network_id=net["Id"])
    def merge(raw):
        previous = _preferences(raw, root)
        merged = {**previous, **cfg}
        return raw if previous == merged else formatted(merged)

    scratch = local(profile, "cue/legacy-cleanup")
    with file_lock(local(scratch, "installer.lock"), wait=True):
        edit(profile, project_settings(profile, root), merge, scratch=scratch)


_IMPORT_STATE = """
import os, shutil, sqlite3, stat, sys, tempfile
from contextlib import closing
from pathlib import Path
from cue.store import Store

project = sys.argv[1]
source, dest = (map(Path, sys.argv[2:]) if len(sys.argv) == 4
                else (Path('/source/tasks.sqlite'), Path('/state/tasks.sqlite')))
for path in (source, dest):
    for suffix in ('', '-wal', '-shm', '-journal'):
        item = Path(str(path) + suffix)
        if item.is_symlink() or (item.exists() and not stat.S_ISREG(item.stat().st_mode)):
            raise SystemExit('Banco ou journal redirecionado ou incompatível')
        if suffix and item.exists() and not path.exists():
            raise SystemExit('Journal sem o banco correspondente; estado preservado')
if not source.is_file():
    raise SystemExit('Banco antigo ausente')

# Compare the definitions and metadata of a freshly initialized Store before
# writing to an existing destination. Extra tables, indexes and triggers are user data too.
def schema(db, namespace):
    return db.execute('SELECT type,name,tbl_name,sql FROM ' + namespace +
                      '.sqlite_schema ORDER BY type,name').fetchall()

with tempfile.TemporaryDirectory() as tmp:
    local = Path(tmp)/source.name
    for suffix in ('', '-wal', '-journal'):
        path = Path(str(source) + suffix)
        if path.is_file():
            shutil.copyfile(path, str(local) + suffix)
    with closing(sqlite3.connect(local)) as original:
        if original.execute('SELECT project FROM binding').fetchall() != [(project,)]:
            raise SystemExit('Vínculo do histórico antigo divergente')
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
                fresh = Path(directory) / 'tasks.sqlite'
                with closing(sqlite3.connect(fresh)) as target:
                    original.backup(target)
                try:
                    os.link(fresh, dest)
                except FileExistsError:
                    pass  # Verify the concurrent winner under the SQLite write reservation below.
                else:
                    sys.exit()

    # info/list can initialize an otherwise empty personal Store. Import into its
    # live SQLite database, including the WAL, without replacing its file or sidecars.
    fresh_store = Store(':memory:', project)
    with closing(fresh_store.db) as baseline:
        baseline.row_factory = None
        expected_schema = schema(baseline, 'main')
    with closing(sqlite3.connect(dest, timeout=10)) as db, db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('ATTACH ? AS legacy', (str(local),))
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT project FROM main.binding').fetchall() != [(project,)]:
            raise SystemExit('Vínculo do histórico pessoal divergente')
        if any(schema(db, ns) != expected_schema for ns in ('main', 'legacy')):
            raise SystemExit('Esquema divergente; históricos preservados')
        # Proposal state/journal and approval decisions can be changed by an authorized
        # operation after adoption. Requests, results, event payloads and patch contents are immutable.
        columns = {'tasks': 'id,key,request,state,session,parent,result',
                   'events': 'seq,task,detail', 'proposals': 'id,task,delta,indices,base',
                   'approvals': 'id,task,body'}
        personal_work = any(db.execute('SELECT 1 FROM main.' + table + ' LIMIT 1').fetchone()
                            for table in columns)
        for meta in ('user_version', 'application_id'):
            current = db.execute('PRAGMA main.' + meta).fetchone()[0]
            prior = db.execute('PRAGMA legacy.' + meta).fetchone()[0]
            if current != prior:
                if current or personal_work:
                    raise SystemExit('Metadados divergentes; históricos preservados')
                db.execute('PRAGMA main.' + meta + '=' + str(prior))
        for table, fields in columns.items():
            if personal_work:
                absent = db.execute('SELECT ' + fields + ' FROM legacy.' + table +
                                    ' EXCEPT SELECT ' + fields + ' FROM main.' + table + ' LIMIT 1').fetchone()
                if absent:
                    raise SystemExit('O volume pessoal já tem outro histórico; ambos foram preservados')
            else:
                db.execute('INSERT INTO main.' + table + ' SELECT * FROM legacy.' + table)
"""


def checkout_runtime(profile, root):
    if not (root / ".git").is_dir() or redirected(root / ".git"):
        raise ValueError("O chat deve estar em um checkout Git local autorizado")
    user = settings(profile)
    if user["version"] != __version__:
        raise ValueError("A ponte e o runtime pessoal precisam da mesma atualização")
    project = identity(root)
    runtime = profile_id(profile, project)
    prefs = preferences(profile, root)
    target = prefs.get("target") or {"source": str(root), "container": None}
    if host_path(target["source"]) != host_path(str(root)):
        raise ValueError("O alvo de teste pertence a outro checkout")
    cfg = dict(project=project, root=str(root), personal=True, runtime_id=runtime, account=user["account"],
               provider=user["provider"], target=target, test=prefs.get("test", []),
               slots=prefs.get("slots", 4), excluded_paths=prefs.get("excluded_paths", []),
               signer=prefs.get("signer"), network=prefs.get("network"), network_id=prefs.get("network_id"),
               legacy_state=prefs.get("legacy_state"))
    image = user["service_image"]
    with file_lock(local(profile, f"cue/locks/{runtime}.lock"), wait=True):
        old = service_id(runtime)
        if old:
            info = json.loads(docker("inspect", "--type", "container", old))[0]
            labels = info["Config"]["Labels"]
            mounts = {m["Destination"]: m for m in info["Mounts"]}
            if (labels.get("io.cue.installation") != "personal" or labels.get("io.cue.checkout") != project
                    or host_path(mounts["/workspace"]["Source"]) != host_path(str(root))
                    or mounts["/state"].get("Name") != f"cue-{runtime}-state"):
                raise ValueError("O serviço encontrado diverge do vínculo pessoal")
            previous = json.loads(next(e[11:] for e in info["Config"]["Env"] if e.startswith("CUE_CONFIG=")))
            if previous == cfg and info["Image"] == image:
                if not info["State"]["Running"]:
                    docker("start", old)
                    ready_service(old, project)
                return {"service": old, "project": project, "root": str(root)}
            stop_idle(info, project, storage=runtime)
            docker("rename", old, f"cue-rollback-{runtime}-{old[:12]}")
        new = None
        try:
            if cfg["legacy_state"]:
                if cfg["legacy_state"] != project:
                    raise ValueError("O histórico antigo pertence a outro projeto")
                legacy = verify_volume(project, "state")
                if docker("ps", "-q", "--filter", "volume=" + legacy):
                    raise ValueError("Conclua a migração do serviço antigo antes de importar seu histórico")
                state = ensure_volume(runtime, "state", personal=True)
                docker("run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp",
                       "--volume", legacy + ":/source:ro", "--volume", state + ":/state",
                       "--entrypoint", "python", image, "-c", _IMPORT_STATE, project)
            new = start_service(root, cfg, image)
            ready_service(new, project)
        except BaseException:
            if new:
                docker("rm", "-f", new)
            if old:
                docker("rename", old, container_name(root, runtime, "service"))
                docker("start", old)
            raise
        for retired in rollback_ids(runtime):
            docker("rm", retired)
        return {"service": new, "project": project, "root": str(root)}
