"""Project-local package publication and conservative removal of generated files."""
import hashlib
import json
import os
import re
import stat
import tempfile
import tomllib
from contextlib import contextmanager
from pathlib import Path


SOURCE = Path(__file__).resolve().parent.parent / "plugin"
PACKAGE = "plugins/cue-antigravity"
LEGACY = ".cue-plugin"
CATALOGS = (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json")
EXCLUDE_LINE = b"/plugins/cue-antigravity/"
# Hashes of the distributed 0.2.3 files. The installer generated plugin.json
# from the release manifest with the bound package name, and binding.json per root.
RELEASE_023 = {
    "bridge.mts": "6e4e55cdeeb6f7a233cb56406b44414b38329089fa663642e73a13db92a88c58",
    "mcp.json": "63dc0a741ae5f578846bdbb289e5904cf1126e8e18adc0e9ec8fde1d6027caca",
    "plugin.json": "a35015462ed19e4654ed885a6b898a7e8e2d03af3906d3a7133ff36c012a0a5b",
    "skills/investigar/SKILL.md": "415c10261638abe1ca67c53db62afeb0b759e7ec5e5d6162884118710909209c",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def formatted(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def redirected(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) &
                                               stat.FILE_ATTRIBUTE_REPARSE_POINT)


def local(root, name):
    current = root
    for part in Path(name).parts:
        if part in ("..", ".") or Path(part).anchor:
            raise ValueError(f"Caminho inválido: {name}")
        current = current / part
        if redirected(current):
            raise ValueError(f"Destino redirecionado, preservado: {current}")
    return current


def read(path):
    try:
        if redirected(path):
            raise ValueError(f"Destino redirecionado: {path}")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def private(root):
    return local(root, ".git/cue-antigravity")


def install_lock(root, *, scratch=None):
    directory = scratch if scratch is not None else private(root)
    lock = local(root, (directory / "installer.lock").relative_to(root))
    return file_lock(lock)


@contextmanager
def file_lock(lock, *, wait=False):
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def receipt(root, b):
    path = local(root, ".git/cue-antigravity/release.json")
    raw = read(path)
    if raw is None:
        return path, {}
    data = json.loads(raw)
    if data.get("binding") != b or not isinstance(data.get("hashes"), dict):
        raise ValueError(f"Recibo incompatível com a instalação: {path}")
    return path, data


def backup_name(root, path, scratch=None):
    key = sha(path.relative_to(root).as_posix().encode())
    directory = scratch if scratch is not None else private(root)
    return local(root, (directory / ("previous-" + key)).relative_to(root))


def recover_file(root, path, scratch=None):
    """After loss of the installer, expose the original again if publication was interrupted."""
    backup = backup_name(root, path, scratch)
    if backup.exists() and not path.exists():
        try:
            publish_exclusive(backup, path)
        except FileExistsError:
            pass


def publish_exclusive(source, path):
    if os.name == "nt":
        os.rename(source, path)  # Windows rename fails if the destination exists.
    else:
        os.link(source, path)


def edit(root, path, transform, *, scratch=None):
    """Move the *actual* previous version aside before publishing with exclusive create.

    Editors need not honor our installer lock. If a later editor creates the path
    in the short publication window, its file and the displaced original both survive.
    """
    recover_file(root, path, scratch)
    backup = backup_name(root, path, scratch)
    previous = read(path)
    if backup.exists():
        saved = read(backup)
        if previous not in (saved, transform(saved)):
            raise ValueError(f"Edições concorrentes preservadas: {path} e {backup}")
        backup.unlink()
    new = transform(previous)
    if previous == new:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if previous is not None:
        os.rename(path, backup)
    try:
        displaced = read(backup)
        new = transform(displaced)
        if new is not None:
            with tempfile.NamedTemporaryFile(dir=backup.parent, delete=False) as tmp:
                stage = Path(tmp.name)
                tmp.write(new)
                tmp.flush()
                os.fsync(tmp.fileno())
            try:
                if displaced is not None:
                    stage.chmod(stat.S_IMODE(backup.stat().st_mode))
                publish_exclusive(stage, path)
            finally:
                stage.unlink(missing_ok=True)
        elif path.exists():
            raise ValueError(f"O arquivo mudou durante a remoção: {path}")
        if read(backup) != displaced:
            raise ValueError(f"Edições concorrentes preservadas: {path} e {backup}")
        backup.unlink(missing_ok=True)
    except FileExistsError as exc:
        raise ValueError(f"Arquivo criado durante a publicação: {path}. Original preservado em {backup}") from exc
    except BaseException:
        recover_file(root, path, scratch)
        raise


def catalog(data, path, default_name):
    value = json.loads(data) if data is not None else {"name": default_name, "plugins": []}
    if (not isinstance(value, dict) or not isinstance(value.get("name"), str) or not value["name"]
            or not isinstance(value.get("plugins"), list)
            or any(not isinstance(p, dict) or not isinstance(p.get("name"), str) for p in value["plugins"])):
        raise ValueError(f"Estrutura inválida do catálogo: {path}")
    return value


def bound(root, project, directory):
    marker = local(root, directory + "/binding.json")
    raw = read(marker)
    if raw is None:
        return None
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("project") != project or obj.get("root") != str(root):
        raise ValueError(f"Vínculo pertence a outro projeto: {marker}")
    market, package = obj.get("marketplace"), obj.get("package")
    if not isinstance(market, str) or not market or package != package_name(project, market):
        raise ValueError(f"Identidade de pacote incompatível: {marker}")
    return binding(root, project, market)


def package_name(project, market):
    own = "cue-" + project
    return "cue" if market == own else own


def binding(root, project, market):
    return dict(project=project, root=str(root), marketplace=market, package=package_name(project, market))


def catalog_entry(package):
    return {"name": package, "source": {"source": "local", "path": "./" + PACKAGE},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Developer Tools"}


def matched(data, b):
    items = [item for item in data["plugins"] if item["name"] == b["package"]]
    if len(items) > 1:
        raise ValueError(f"Entradas duplicadas para {b['package']}")
    if items:
        src = items[0].get("source")
        if (not isinstance(src, dict) or src.get("source") != "local"
                or src.get("path") not in ("./" + PACKAGE, "./" + LEGACY)):
            raise ValueError("Nome do Cue ocupado por outro pacote no catálogo")
        return items[0]


def locate(root, project, *, removing=False, verified=False):
    old = bound(root, project, LEGACY)
    new = bound(root, project, PACKAGE)
    if new and old and new != old:
        raise ValueError("Vínculos da instalação anterior e da nova divergem")
    if local(root, PACKAGE).exists() and not new and not removing:
        raise ValueError(f"Destino ocupado, preservado: {root / PACKAGE}")
    b = new or old
    if removing and not b:
        raw = read(local(root, ".git/cue-antigravity/release.json"))
        if raw:
            remembered = json.loads(raw).get("binding", {})
            if isinstance(remembered.get("marketplace"), str):
                candidate = binding(root, project, remembered["marketplace"])
                if remembered == candidate:
                    b = candidate
    catalogs = []
    for name in CATALOGS:
        path = local(root, name)
        recover_file(root, path)
        raw = read(path)
        if raw is not None:
            data = catalog(raw, path, None)
            catalogs.append((path, data))
    if b:
        choices = [(p, d) for p, d in catalogs if d["name"] == b["marketplace"]]
        found = [(p, d) for p, d in choices if matched(d, b) is not None]
        if len(found or choices) == 1:
            return (found or choices)[0][0], b, bool(old or new)
        if not catalogs and (new or removing) and b["marketplace"] == "cue-" + project:
            # New tree successfully prepared; first catalog not published yet.
            return local(root, CATALOGS[0]), b, True
        raise ValueError("O catálogo escolhido no binding está ausente ou é ambíguo")
    if removing:
        candidates = []
        for path, data in catalogs:
            candidate = binding(root, project, data["name"])
            if matched(data, candidate):
                candidates.append((path, candidate))
        if candidates and not verified and len(candidates) == 1:
            verified = cached_binding(candidates[0][1])
        if len(candidates) > 1 or (candidates and not verified):
            raise ValueError("Entrada sem binding local; é necessário comprovar o serviço ou cache do projeto")
        return (*candidates[0], True) if candidates else (None, None, False)
    path, data = catalogs[0] if catalogs else (local(root, CATALOGS[0]), {"name": "cue-" + project, "plugins": []})
    b = binding(root, project, data["name"])
    if matched(data, b) is not None:
        raise ValueError("Entrada já existente sem binding reconhecido")
    return path, b, False


def cached_binding(b):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    market = b["marketplace"]
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", market):
        return False
    base = local(home, "plugins/cache/" + market + "/" + b["package"])
    if base.is_dir():
        for version in base.iterdir():
            if version.is_dir() and not redirected(version):
                raw = read(version / "binding.json")
                if raw and json.loads(raw) == b:
                    return True
    return False


def catalog_change(path, b, *, removing=False, existing=True, require_item=False):
    def update(raw):
        data = catalog(raw, path, b["marketplace"])
        if data["name"] != b["marketplace"]:
            raise ValueError(f"O catálogo mudou de identidade: {path}")
        item = matched(data, b)
        if removing:
            if item is None:
                return raw
            data["plugins"].remove(item)
        elif item:
            if not existing:
                raise ValueError("A entrada do catálogo foi ocupada durante a instalação")
            if item["source"]["path"] == "./" + PACKAGE:
                return raw
            item["source"]["path"] = "./" + PACKAGE
        else:
            if require_item:
                raise ValueError(f"A entrada do Cue foi removida durante a atualização: {path}")
            data["plugins"].append(catalog_entry(b["package"]))
        result = formatted(data)
        if raw and b"\r\n" in raw:
            result = result.replace(b"\n", b"\r\n")
        return (b"\xef\xbb\xbf" + result) if raw and raw.startswith(b"\xef\xbb\xbf") else result
    return update


def config_change(b, removing):
    key = b["package"] + "@" + b["marketplace"]
    header = re.compile(r"^\s*\[\s*plugins\s*\.\s*([\"'])" + re.escape(key) + r"\1\s*\]\s*(?:#.*)?$")
    def update(raw):
        body = (raw or b"").decode("utf-8-sig")
        opts = tomllib.loads(body).get("plugins", {}).get(key)
        if opts is not None and not isinstance(opts, dict):
            raise ValueError(f"Configuração inválida de {key}")
        lines = body.splitlines(keepends=True)
        if not removing:
            if opts is not None and "enabled" in opts:
                return raw
            nl = "\r\n" if "\r\n" in body else "\n"
            for i, line in enumerate(lines):
                if header.fullmatch(line.rstrip("\r\n")):
                    lines[i] = line.rstrip("\r\n") + nl + "enabled = true" + nl
                    changed = "".join(lines).encode()
                    return b"\xef\xbb\xbf" + changed if raw.startswith(b"\xef\xbb\xbf") else changed
            changed = (raw or b"") + (nl + "[plugins." + json.dumps(key) + "]" + nl + "enabled = true" + nl).encode()
            tomllib.loads(changed.decode("utf-8-sig"))  # Reject incompatible inline definitions before publication.
            return changed
        if opts is None or "enabled" not in opts or opts["enabled"] is False:
            return raw
        for idx, line in enumerate(lines):
            if not header.fullmatch(line.rstrip("\r\n")):
                continue
            end = next((i for i in range(idx + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
            block = lines[idx+1:end]
            assignments = [i for i, ln in enumerate(block) if re.fullmatch(r"\s*enabled\s*=\s*true\s*(?:#.*)?", ln.rstrip("\r\n"))]
            if len(assignments) != 1:
                break
            i = assignments[0]
            comment = block[i].partition("#")[2]
            block[i:i+1] = ["#" + comment] if comment else []
            remove_header = not any(ln.strip() for ln in block) and "#" not in line
            lines[idx:end] = ([] if remove_header else [line]) + block
            changed = "".join(lines)
            if "enabled" in tomllib.loads(changed).get("plugins", {}).get(key, {}):
                break
            encoded = changed.encode()
            return (b"\xef\xbb\xbf" + encoded) if raw.startswith(b"\xef\xbb\xbf") else encoded
        raise ValueError(f"Configuração personalizada de {key}; confira a ativação antes de desinstalar")
    return update


def release_files(b):
    files = {}
    for f in SOURCE.rglob("*"):
        if f.is_file():
            files[f.relative_to(SOURCE).as_posix()] = f.read_bytes()
    manifest = json.loads(files["plugin.json"])
    manifest["name"] = b["package"]
    files["plugin.json"] = formatted(manifest)
    files["binding.json"] = json.dumps(b).encode()
    return files


def legacy_intact(name, raw, b):
    if name == "binding.json":
        return raw == json.dumps(b).encode()
    if name == "plugin.json":
        try:
            manifest = json.loads(raw)
            if manifest.get("name") != b["package"] or raw != formatted(manifest):
                return False
            manifest["name"] = "cue"
            raw = formatted(manifest)
        except (ValueError, AttributeError):
            return False
    return sha(raw) == RELEASE_023.get(name)


def report_remaining(root, directory):
    base = local(root, directory)
    if not base.exists():
        return
    for here, dirs, files in os.walk(base, followlinks=False):
        for name in dirs.copy():
            if redirected(Path(here) / name):
                dirs.remove(name)
                files.append(name)
        for name in sorted(files):
            print("Preservado:", Path(here) / name)


def prune(root, directory, b, files, installed_hashes=None):
    if bound(root, b["project"], directory) != b:
        report_remaining(root, directory)
        return
    # Removing the binding last allows recovery after interruption of any earlier unlink.
    for name in sorted(files, key=lambda n: n == "binding.json"):
        try:
            path = local(root, directory + "/" + name)
        except ValueError:
            continue
        recover_file(root, path)
        if path.is_file():
            def remove(raw):
                if raw is None:
                    return None
                if directory == LEGACY:
                    return None if legacy_intact(name, raw, b) else raw
                if raw == files[name] or sha(raw) == (installed_hashes or {}).get(name):
                    return None
                return raw
            edit(root, path, remove)
            parent = path.parent
            while parent != (root / directory).parent and parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    report_remaining(root, directory)


def stage_package(root, b, files, hashes):
    dest = local(root, PACKAGE)
    updating = dest.exists()
    if updating:
        outdated = {}
        for name, expected in files.items():
            path = local(root, PACKAGE + "/" + name)
            recover_file(root, path)
            raw = read(path)
            if raw == expected:
                continue
            if ((raw is not None and hashes.get(name) != sha(raw))
                    or (raw is None and (name in hashes or not hashes))):
                raise ValueError(f"Arquivo instalado ausente ou personalizado, preservado: {dest / name}")
            outdated[name] = raw
        if not outdated:
            return
    stage = local(root, ".git/cue-antigravity/stage")
    stage.mkdir(parents=True, exist_ok=True)
    for name, expected in files.items():
        path = local(root, ".git/cue-antigravity/stage/" + name)
        if read(path) != expected:
            atomic(path, expected)
    present = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file() or redirected(p)}
    if present != set(files) or any(read(stage / n) != v for n, v in files.items()):
        raise ValueError(f"A cópia em preparação diverge, preservada: {stage}")
    if updating:
        for name, previous in outdated.items():
            def replace(raw):
                if raw != previous:
                    raise ValueError(f"Arquivo instalado mudou durante a atualização: {dest / name}")
                return files[name]
            edit(root, local(root, PACKAGE + "/" + name), replace)
        for name in files:
            (stage / name).unlink()
        for sub in sorted(stage.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            sub.rmdir()
        stage.rmdir()
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise ValueError(f"Destino ocupado durante a preparação: {dest}")
        stage.rename(dest)


def add_exclude(raw):
    if EXCLUDE_LINE in (raw or b"").splitlines():
        return raw
    nl = b"\r\n" if b"\r\n" in (raw or b"") else b"\n"
    prefix = nl if raw and not raw.endswith(b"\n") else b""
    return (raw or b"") + prefix + EXCLUDE_LINE + nl


def original_hash(raw):
    return sha(raw) if raw is not None else "absent"


def restore_spacing(raw, expected):
    if expected == "absent" and not (raw or b"").strip():
        return None
    if raw is not None:
        for candidate in (raw, raw.removesuffix(b"\r\n"), raw.removesuffix(b"\n")):
            if sha(candidate) == expected:
                return candidate
    return raw


def install_package(root, project):
    with install_lock(root):
        return install_package_locked(root, project)


def install_package_locked(root, project):
    market, b, existing = locate(root, project)
    initial = read(market)
    require_item = matched(catalog(initial, market, b["marketplace"]), b) is not None
    files = release_files(b)
    config = local(root, ".codex/config.toml")
    recover_file(root, config)
    activation = config_change(b, False)
    activation(read(config))
    ledger, record = receipt(root, b)
    stage_package(root, b, files, record.get("hashes", {}))
    exclude = local(root, ".git/info/exclude")
    recover_file(root, exclude)
    generated_exclude = record.get("added_exclude", EXCLUDE_LINE not in (read(exclude) or b"").splitlines())
    next_record = dict(binding=b, hashes={n: sha(v) for n, v in files.items()}, added_exclude=generated_exclude,
                       config_original=record.get("config_original", original_hash(read(config))),
                       exclude_original=record.get("exclude_original", original_hash(read(exclude))),
                       created_catalog=record.get("created_catalog", initial is None))
    if record != next_record:
        atomic(ledger, formatted(next_record))
    edit(root, exclude, add_exclude)
    edit(root, market, catalog_change(market, b, existing=existing, require_item=require_item))
    edit(root, config, activation)
    prune(root, LEGACY, b, files)
    return market


def uninstall_package(root, project, *, verified=False):
    with install_lock(root):
        return uninstall_package_locked(root, project, verified=verified)


def uninstall_package_locked(root, project, *, verified=False):
    market, b, _ = locate(root, project, removing=True, verified=verified)
    if not b:
        for directory in (PACKAGE, LEGACY):
            report_remaining(root, directory)
        return
    config = local(root, ".codex/config.toml")
    recover_file(root, config)
    ledger, record = receipt(root, b)
    activation = config_change(b, True)
    edit(root, config, lambda raw: restore_spacing(activation(raw), record.get("config_original")))
    remove_item = catalog_change(market, b, removing=True)
    def remove_catalog(raw):
        remaining = remove_item(raw)
        if (remaining and record.get("created_catalog")
                and json.loads(remaining) == {"name": b["marketplace"], "plugins": []}):
            return None
        return remaining
    edit(root, market, remove_catalog)
    files = release_files(b)
    for directory in (LEGACY, PACKAGE):
        prune(root, directory, b, files, record.get("hashes", {}))
    if record.get("added_exclude"):
        exclude = local(root, ".git/info/exclude")
        def remove_exclude(raw):
            remaining = b"".join(line for line in raw.splitlines(keepends=True)
                                 if line.rstrip(b"\r\n") != EXCLUDE_LINE) if raw else raw
            return restore_spacing(remaining, record.get("exclude_original"))
        edit(root, exclude, remove_exclude)
    ledger.unlink(missing_ok=True)
