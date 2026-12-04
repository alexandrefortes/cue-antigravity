"""Publish the shared Cue distribution and activate it in one Codex profile."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib

from .installation import atomic, catalog, catalog_entry, edit, file_lock, formatted, local, read, redirected, sha

ROOT = Path(__file__).resolve().parents[1]
MARKET = "cue-personal"
PACKAGE = "cue-antigravity"
PLUGIN_ID = PACKAGE + "@" + MARKET
SOURCE_PATH = "plugins/" + PACKAGE


def profile_path():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()


def _files(profile, source):
    files = {}
    for path in (source / "plugin").rglob("*"):
        if redirected(path):
            raise ValueError(f"Link na distribuição: {path}")
        if path.is_file():
            files[path.relative_to(source / "plugin").as_posix()] = path.read_bytes()
    if "binding.json" in files or any(name.startswith("runtime/") for name in files):
        raise ValueError("Distribuição pessoal contém binding ou runtime preexistente")
    manifest = json.loads(files["plugin.json"])
    manifest["name"] = PACKAGE
    files["plugin.json"] = formatted(manifest)
    files["runtime/setup_cue.py"] = (source / "setup_cue.py").read_bytes()
    for path in (source / "cue").glob("*.py"):
        if redirected(path):
            raise ValueError(f"Link no runtime: {path}")
        files["runtime/cue/" + path.name] = path.read_bytes()
    files["runtime/host.json"] = formatted({"python": sys.executable, "profile": str(profile)})
    return files


def _inventory(tree, accepted_dirs=None):
    hashes = {}
    def unreadable(error):
        raise error
    for folder, dirs, names in os.walk(tree, onerror=unreadable if accepted_dirs is not None else None):
        for name in [*dirs, *names]:
            path = Path(folder) / name
            if redirected(path):
                raise ValueError(f"Link preservado na cópia do Cue: {path}")
        if accepted_dirs is not None:
            for name in dirs:
                path = Path(folder) / name
                if path.relative_to(tree) not in accepted_dirs:
                    raise ValueError(f"Diretório desconhecido no cache do Cue: {path}")
        for name in names:
            path = Path(folder) / name
            if not stat.S_ISREG(path.stat().st_mode):
                raise ValueError(f"Arquivo especial na cópia do Cue: {path}")
            hashes[path.relative_to(tree).as_posix()] = sha(path.read_bytes())
    return hashes


def _check(tree, expected, *, allow_missing=False):
    accepted_dirs = {p for name in expected for p in Path(name).parents} if allow_missing else None
    observed = _inventory(tree, accepted_dirs)
    paths = observed.keys() if allow_missing else observed.keys() | expected.keys()
    names = sorted(n for n in paths if observed.get(n) != expected.get(n))
    if names:
        raise ValueError(f"Arquivos alterados, ausentes ou desconhecidos em {tree}: {', '.join(names)}")


def _discard_backup(tree, old):
    # An interrupted cleanup may have already removed some of the known files.
    observed = _inventory(tree)
    for name, digest in observed.items():
        if old.get(name) != digest:
            raise ValueError(f"Arquivo personalizado preservado: {tree / name}")
    for name in observed:
        (tree / name).unlink()
    for folder, _, _ in os.walk(tree, topdown=False):
        Path(folder).rmdir()


def _prune_source(source, hashes):
    """Leave local edits, extra files and redirected paths in place."""
    for name, digest in hashes.items():
        try:
            path = local(source, name)
            contents = read(path)
        except (ValueError, IsADirectoryError):
            continue
        if contents is not None and sha(contents) == digest:
            path.unlink()
    parents = {source, *(p for name in hashes for p in (source / name).parents if source in p.parents)}
    for path in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        try:
            local(source, path.relative_to(source)).rmdir()
        except (OSError, ValueError):
            pass


def _recover_package(live, state):
    backup = local(state, "previous-package")
    ledger = local(state, "release.json")
    pending = local(state, "publishing.json")
    current = json.loads(read(ledger) or b"null")
    tx = json.loads(read(pending) or b"null")
    if tx:
        if backup.exists() and not live.exists():
            backup.rename(live)
        elif live.is_dir() and _inventory(live) == tx["next"]:
            if backup.exists():
                _discard_backup(backup, tx["previous"])
            atomic(ledger, formatted(tx["next"]))
            current = tx["next"]
        elif backup.exists():
            raise ValueError(f"Pacote publicado mudou durante a instalação, versões preservadas: {live}, {backup}")
        pending.unlink()
    if backup.exists():
        raise ValueError(f"Cópia anterior preservada sem recibo: {backup}")
    return current


def _publish_package(market, state, files):
    live = local(market, SOURCE_PATH)
    backup = local(state, "previous-package")
    current = _recover_package(live, state)
    desired = {name: sha(contents) for name, contents in files.items()}
    if live.exists():
        if current is None or not live.is_dir():
            raise ValueError(f"Destino pessoal ocupado, preservado: {live}")
        _check(live, current)
        if current == desired:
            return
    elif current is not None:
        raise ValueError(f"Pacote pessoal registrado ausente: {live}")
    with tempfile.TemporaryDirectory(prefix="stage-", dir=state) as tmp:
        staged = Path(tmp) / "package"
        for name, contents in files.items():
            target = staged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)
        _check(staged, desired)
        pending = local(state, "publishing.json")
        atomic(pending, formatted({"previous": current, "next": desired}))
        live.parent.mkdir(parents=True, exist_ok=True)
        if current is not None:
            live.rename(backup)
        staged.rename(live)
        if backup.exists():
            _discard_backup(backup, current)
        atomic(local(state, "release.json"), formatted(desired))
        pending.unlink()


def _catalog_contents(raw, path, removing=False):
    data = catalog(raw, path, MARKET)
    if data["name"] != MARKET:
        raise ValueError(f"Marketplace pessoal ocupado: {path}")
    entries = [p for p in data["plugins"] if p["name"] == PACKAGE]
    expected = catalog_entry(PACKAGE)
    if entries:
        if len(entries) != 1 or entries[0].get("source") != expected["source"]:
            raise ValueError(f"Identidade {PLUGIN_ID} ocupada no catálogo: {path}")
        if removing:
            data["plugins"].remove(entries[0])
            return None if data == {"name": MARKET, "plugins": []} else formatted(data)
        return raw
    if removing:
        return raw
    data["plugins"].append(expected)
    return formatted(data)


def _cli(binary, profile, *args):
    proc = subprocess.run([str(binary), "plugin", *args, "--json"], cwd=profile,
                          env={**os.environ, "CODEX_HOME": str(profile)}, capture_output=True, timeout=120)
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors="replace").strip() or "Falha no CLI de plugins do Codex")
    return json.loads(proc.stdout)


def _configured(binary, profile, market):
    rows = _cli(binary, profile, "marketplace", "list")["marketplaces"]
    matches = [m for m in rows if m["name"] == MARKET]
    if any(Path(m["root"]).resolve() != market for m in matches):
        raise ValueError(f"Nome de marketplace ocupado: {MARKET}")
    return bool(matches)


def install_personal(profile=None, binary=None, *, source=ROOT):
    """Return the personal catalog, after verifying the installed package against its source."""
    profile = Path(profile).expanduser().resolve() if profile else profile_path()
    binary = binary or shutil.which("codex")
    if not binary:
        raise ValueError("Informe o executável do Codex com --codex")
    market = local(profile, "cue/marketplace")
    state = local(profile, "cue/installer")
    path = local(market, ".agents/plugins/marketplace.json")
    with file_lock(local(state, "install.lock")):
        registered = _configured(binary, profile, market)
        _catalog_contents(read(path), path)
        files = _files(profile, Path(source))
        _publish_package(market, state, files)
        edit(profile, path, lambda raw: _catalog_contents(raw, path), scratch=state)
        # Relative to CODEX_HOME: a literal # in an absolute Windows path is parsed as a Git ref.
        if not registered:
            added = _cli(binary, profile, "marketplace", "add", "./cue/marketplace")
            if added["marketplaceName"] != MARKET or Path(added["installedRoot"]).resolve() != market:
                raise ValueError("Codex registrou uma fonte pessoal diferente da esperada")
        version = json.loads(files["plugin.json"])["version"]
        cache = local(profile, f"plugins/cache/{MARKET}/{PACKAGE}/{version}")
        expected = {name: sha(contents) for name, contents in files.items()}
        cache_receipt = local(state, "cache-" + sha(version.encode()) + ".json")
        cached = _inventory(cache) if cache.is_dir() else None
        if cached is not None and cached != expected and cached != json.loads(read(cache_receipt) or b"null"):
            raise ValueError(f"Cópia personalizada no cache, preservada: {cache}")
        listing = _cli(binary, profile, "list", "--marketplace", MARKET)["installed"]
        enabled = any(p["pluginId"] == PLUGIN_ID and p.get("enabled") and p.get("version") == version
                      and Path(p["source"]["path"]).resolve() == market / SOURCE_PATH for p in listing)
        if not enabled or cached != expected:
            installed = _cli(binary, profile, "add", PLUGIN_ID)
            if installed["pluginId"] != PLUGIN_ID or Path(installed["installedPath"]).resolve() != cache:
                raise ValueError("Codex carregou uma cópia pessoal diferente da esperada")
            _check(cache, expected)
        if json.loads(read(cache_receipt) or b"null") != expected:
            atomic(cache_receipt, formatted(expected))
        return path


def _toml_value(value):
    if isinstance(value, dict):
        return "{" + ", ".join(json.dumps(k, ensure_ascii=False) + " = " + _toml_value(v)
                               for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, float):
        return repr(value)
    return json.dumps(value, ensure_ascii=False)


def _preferences(raw):
    options = tomllib.loads((raw or b"").decode("utf-8-sig")).get("plugins", {}).get(PLUGIN_ID, {})
    return {key: value for key, value in options.items() if key != "enabled"}


def _restore_preferences(raw, section):
    desired = _preferences(section)
    observed = _preferences(raw)
    if observed == desired:
        return raw
    if observed:
        raise ValueError("Preferências do Cue alteradas durante a desinstalação; ambas as versões foram preservadas")
    restored = (raw or b"").rstrip(b"\r\n") + b"\n\n" + section
    if _preferences(restored) != desired:
        raise ValueError("Falha ao restaurar preferências do Cue")
    return restored


def uninstall_personal(profile=None, binary=None):
    profile = Path(profile).expanduser().resolve() if profile else profile_path()
    market = local(profile, "cue/marketplace")
    state = local(profile, "cue/installer")
    if not state.is_dir():
        return []
    binary = binary or shutil.which("codex")
    if not binary:
        raise ValueError("Informe o executável do Codex com --codex")
    with file_lock(local(state, "install.lock")):
        source = local(market, SOURCE_PATH)
        current = _recover_package(source, state)
        if current is None:
            return []
        registered = _configured(binary, profile, market)
        path = local(market, ".agents/plugins/marketplace.json")
        _catalog_contents(read(path), path, removing=True)
        caches = local(profile, f"plugins/cache/{MARKET}/{PACKAGE}")
        if caches.exists():
            receipts = {p.name: json.loads(read(local(state, p.name))) for p in state.glob("cache-*.json")}
            active = [name for name, hashes in receipts.items() if hashes == current]
            for cached in caches.iterdir():
                local(caches, cached.name)
                if not cached.is_dir():
                    raise ValueError(f"Entrada inesperada no cache do Cue: {cached}")
                receipt = "cache-" + sha(cached.name.encode()) + ".json"
                expected = receipts.get(receipt)
                # Desktop can prune files in a retired cache while a chat holds its cwd open.
                retired = len(active) == 1 and receipt != active[0] and expected is not None
                _check(cached, expected if expected is not None else current, allow_missing=retired)
        # The official remove command deletes the entire [plugins."<id>"] table.
        # Retain the user's options separately while Codex removes just this plugin.
        config = local(profile, "config.toml")
        saved = local(state, "plugin-preferences.toml")
        opts = _preferences(read(config))
        if opts:
            if saved.exists() and _preferences(read(saved)) != opts:
                raise ValueError(f"Preferências concorrentes preservadas: {saved} e {config}")
            if not saved.exists():
                text = "[plugins." + json.dumps(PLUGIN_ID) + "]\n"
                text += "".join(json.dumps(key, ensure_ascii=False) + " = " + _toml_value(v) + "\n" for key, v in opts.items())
                atomic(saved, text.encode())
        _cli(binary, profile, "remove", PLUGIN_ID)
        section = read(saved)
        if section is not None:
            edit(profile, config, lambda raw: _restore_preferences(raw, section), scratch=state)
            saved.unlink()
        edit(profile, path, lambda raw: _catalog_contents(raw, path, removing=True), scratch=state)
        if registered and not path.exists():
            _cli(binary, profile, "marketplace", "remove", MARKET)
        if source.exists():
            _prune_source(source, current)
        local(state, "release.json").unlink()
        return [source] if source.exists() else []
