"""Inventory and retire project-scoped Cue installations when moving to the personal plugin."""
import argparse
import json
import os
import re
import tomllib
from pathlib import Path
from contextlib import closing
import sqlite3

from .installation import (
    CATALOGS, EXCLUDE_LINE, LEGACY, PACKAGE, RELEASE_023, binding, catalog_change, edit,
    formatted, install_lock, legacy_intact, local, read, redirected, restore_spacing, sha,
)


MANAGED = (*(p for p in RELEASE_023 if p != "plugin.json"), "plugin.json", "binding.json")
PROJECT = re.compile(r"[a-f0-9]{24}")


def project_id(root):
    # Import the host installer lazily: it also exposes the legacy-cleanup CLI.
    from setup_cue import identity
    return identity(root)


def host_root(raw):
    if not isinstance(raw, str) or not raw:
        return None
    raw = raw.removeprefix("\\\\?\\")
    if os.name == "nt":
        mount = re.fullmatch(r"/(?:run/desktop/mnt/host|host_mnt|mnt)/([a-zA-Z])/(.*)", raw)
        if mount:
            raw = f"{mount[1]}:/{mount[2]}"
        if not re.match(r"^[A-Za-z]:[\\/]", raw):
            return None
    path = Path(raw)
    return path.resolve() if path.is_absolute() else None


def verified_binding(marker):
    raw = read(marker)
    if not raw:
        return None
    record = json.loads(raw)
    if not isinstance(record, dict):
        return None
    return valid_identity(record)


def valid_identity(record):
    if not isinstance(record, dict):
        return None
    root = host_root(record.get("root"))
    market = record.get("marketplace")
    if root is None or not isinstance(market, str) or not market:
        return None
    b = binding(root, project_id(root), market)
    if record.get("project") != b["project"] or record.get("package") != b["package"]:
        return None
    return root, b


def docker_records():
    from setup_cue import docker
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "label=io.cue.project").split()
    resources = []
    personal_ids = set()
    for c in json.loads(docker("inspect", *ids)) if ids else ():
        labels = c["Config"].get("Labels") or {}
        if labels.get("io.cue.installation") == "personal":
            personal_ids.add(labels.get("io.cue.project"))
            continue
        project = labels.get("io.cue.project", "")
        if not PROJECT.fullmatch(project):
            continue
        cfg = next((json.loads(e[len("CUE_CONFIG="):]) for e in c["Config"].get("Env") or []
                    if e.startswith("CUE_CONFIG=")), {})
        if cfg.get("personal") or cfg.get("runtime_id"):
            personal_ids.add(project)
            continue
        mounts = {m["Destination"]: m for m in c["Mounts"]}
        root = host_root(mounts.get("/workspace", {}).get("Source"))
        resources.append({"id": c["Id"], "project": project, "role": labels.get("io.cue.role"),
                          "name": c["Name"].lstrip("/"), "running": c["State"]["Running"],
                          "root": str(root) if root and project_id(root) == project else None})
    names = docker("volume", "ls", "-q", "--filter", "label=io.cue.project").split()
    volumes = {}
    for v in json.loads(docker("volume", "inspect", *names)) if names else ():
        labels = v.get("Labels") or {}
        project, role = labels.get("io.cue.project", ""), labels.get("io.cue.role")
        if labels.get("io.cue.installation") == "personal":
            personal_ids.add(project)
            continue
        if (PROJECT.fullmatch(project) and role in ("profile", "state")
                and v["Name"] == f"cue-{project}-{role}" and v["Driver"] == "local"
                and v["Scope"] == "local" and not v.get("Options")):
            volumes.setdefault(project, []).append(v["Name"])
    # Short-lived personal helpers use the physical runtime ID as their project label.
    return [r for r in resources if r["project"] not in personal_ids], volumes


def cache_records(home):
    cache = local(home, "plugins/cache")
    records = []
    if not cache.is_dir():
        return records
    for market in cache.iterdir():
        if redirected(market) or not market.is_dir():
            continue
        for package in market.iterdir():
            if (not re.fullmatch(r"cue(?:-[a-f0-9]{24})?", package.name)
                    or redirected(package) or not package.is_dir()):
                continue
            for directory in package.iterdir():
                if redirected(directory) or not directory.is_dir():
                    continue
                verified = verified_binding(directory / "binding.json")
                if verified:
                    root, b = verified
                    if market.name == b["marketplace"] and package.name == b["package"]:
                        records.append((root, b, directory.relative_to(home).as_posix()))
    return records


def belongs(key, project):
    package, sep, market = key.partition("@")
    return sep and market and (package == "cue-" + project or package == "cue" and market == "cue-" + project)


def config(path):
    return tomllib.loads((read(path) or b"").decode("utf-8-sig"))


def inventory_legacy(home, roots=(), *, engine=True):
    """Read known locations only. An explicit root supplements Codex and Docker registration."""
    home = Path(home).resolve(strict=True)
    registry = config(local(home, "config.toml"))
    resources, volumes = docker_records() if engine else ([], {})
    caches = cache_records(home)
    candidates = {Path(r).resolve() for r in roots}
    candidates.update(root for root, _, _ in caches)
    locations = list(registry.get("projects", {}))
    unreadable = []
    for database in home.glob("state_*.sqlite"):
        if redirected(database):
            unreadable.append(database.name)
            continue
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only=ON")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(project_roots)")}
                if "path" in columns:
                    locations.extend(row[0] for row in conn.execute("SELECT path FROM project_roots"))
        except sqlite3.OperationalError:
            unreadable.append(database.name)
    preferences = local(home, "cue/projects")
    if preferences.is_dir():
        for prefs in preferences.glob("*.json"):
            if PROJECT.fullmatch(prefs.stem) and not redirected(prefs):
                stored = json.loads(prefs.read_bytes())
                saved = host_root(stored.get("root"))
                if saved and project_id(saved) == prefs.stem:
                    locations.append(str(saved))
    desktop = read(local(home, ".codex-global-state.json"))
    if desktop:
        for key, roots_value in json.loads(desktop).items():
            if ("-workspace-roots:" in key or key.endswith("-workspace-roots")) and isinstance(roots_value, list):
                locations.extend(p for p in roots_value if isinstance(p, str))
    locations.extend(m.get("source") for m in registry.get("marketplaces", {}).values()
                     if m.get("source_type") == "local")
    locations.extend(r["root"] for r in resources)
    for location in locations:
        root = host_root(location)
        if root:
            candidates.add(root)
    # The installer may have created its own acceptance workspaces before they
    # were ever opened with Desktop. Match their binding to Docker's project ID.
    fixtures = Path(__file__).resolve().parents[1] / ".cue-acceptance"
    if fixtures.is_dir():
        for marker in fixtures.glob("*/.cue-plugin/binding.json"):
            if project_id(marker.parent.parent) in volumes:
                candidates.add(marker.parent.parent)
    projects = []
    persistent = []
    for root in sorted(candidates, key=str):
        project = project_id(root)
        source = {}
        for rel in (LEGACY, PACKAGE):
            marker = local(root, rel + "/binding.json")
            verified = verified_binding(marker)
            if verified and verified[0] == root:
                source[rel] = verified[1]
        cached = {rel: b for candidate, b, rel in caches if candidate == root}
        services = [r for r in resources if r["project"] == project]
        ledger = None
        if (root / ".git").is_dir():
            raw = read(local(root, ".git/cue-antigravity/release.json"))
            if raw:
                verified = valid_identity(json.loads(raw).get("binding"))
                if verified and verified[0] == root:
                    ledger = verified[1]
        activations = [key for key in config(local(root, ".codex/config.toml")).get("plugins", {}) if belongs(key, project)]
        global_keys = [key for key in registry.get("plugins", {}) if belongs(key, project)]
        catalogs = {}
        for rel in CATALOGS:
            raw = read(local(root, rel))
            if not raw:
                continue
            market = json.loads(raw)
            b = binding(root, project, market["name"])
            items = [i for i in market.get("plugins", []) if i.get("name") == b["package"]
                     and i.get("source", {}).get("source") == "local"
                     and i["source"].get("path") in ("./" + LEGACY, "./" + PACKAGE)]
            if items:
                catalogs[rel] = b
        if project in volumes:
            persistent.append({"root": str(root), "project": project, "volumes": sorted(volumes[project])})
        exclusive = registry.get("marketplaces", {}).get("cue-" + project, {})
        own_market = exclusive.get("source_type") == "local" and host_root(exclusive.get("source")) == root
        if source or cached or services or activations or global_keys or catalogs or own_market or ledger:
            projects.append({"root": str(root), "project": project, "packages": source, "cache": cached,
                             "catalogs": catalogs, "activations": activations, "global_activations": global_keys,
                             "exclusive_market": own_market, "receipt": ledger, "containers": services,
                             "retained_volumes": sorted(volumes.get(project, []))})
    known = {p["project"] for p in projects + persistent}
    return {"projects": projects, "persistent_data": persistent, "unreadable_registries": unreadable,
            "unresolved_projects": sorted((set(volumes) | {r["project"] for r in resources}) - known)}


def remove_sections(raw, group, keys):
    """Remove only exact TOML table(s), preserving neighboring bytes and checking the parsed result."""
    if not raw or not keys:
        return raw
    body = raw.decode("utf-8-sig")
    original = tomllib.loads(body)
    active = set(original.get(group, {})) & set(keys)
    if not active:
        return raw
    lines = body.splitlines(keepends=True)
    keep = True
    out = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith("["):
            try:
                header = tomllib.loads(line)
                if header:
                    tomllib.loads("".join(lines[:i]))  # a header inside a multiline string is not a table
                    keep = not any(k in active for k in header.get(group, {}))
            except tomllib.TOMLDecodeError:
                pass
        if keep or line.lstrip().startswith("#"):
            out.append(line)
    result = "".join(out)
    parsed = tomllib.loads(result)
    for k in active:
        del original[group][k]
    if not original[group] and group not in parsed:
        del original[group]
    if original != parsed:
        raise ValueError(f"Declaração TOML de {group} personalizada; conferência manual necessária antes da remoção")
    return (b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + result.encode()


def record_preferences(home, root, project, cfg=None):
    if not root.is_absolute() or root.resolve() != root or project_id(root) != project:
        raise ValueError("Raiz ou identidade inválida para as preferências pessoais")
    prefs = {"root": str(root), "legacy_state": project}
    if cfg:
        if host_root(cfg["target"]["source"]) != root or cfg["project"] != project:
            raise ValueError("A configuração do serviço pertence a outro checkout")
        for key in ("target", "test", "excluded_paths", "slots", "signer", "network", "network_id"):
            if key in cfg:
                prefs[key] = cfg[key]
    dest = local(home, f"cue/projects/{project}.json")
    def combine(raw):
        previous = json.loads(raw) if raw else {}
        if any(k in previous and previous[k] != value for k, value in prefs.items()):
            raise ValueError(f"Preferências pessoais divergem da configuração antiga: {dest}")
        merged = {**previous, **prefs}
        return raw if merged == previous else formatted(merged)
    scratch = local(home, "cue/legacy-cleanup")
    scratch.mkdir(parents=True, exist_ok=True)
    edit(home, dest, combine, scratch=scratch)


def preserve(home, project, area, rel, data):
    path = local(home, f"cue/legacy-backup/{project}/{sha(area.encode())[:16]}/{sha(data)}/{rel}")
    def store_verified(existing):
        if existing is not None and existing != data:
            raise ValueError(f"Cópia de recuperação divergiu: {path}")
        return data
    edit(home, path, store_verified, scratch=local(home, "cue/legacy-cleanup"))
    if read(path) != data:
        raise ValueError(f"Cópia de recuperação divergiu: {path}")
    return str(path)


def retire_tree(home, owner, rel, b, hashes, report):
    tree = local(owner, rel)
    verified = verified_binding(local(owner, rel + "/binding.json"))
    if not verified or verified[1] != b:
        raise ValueError(f"O vínculo mudou antes da retirada: {tree}")
    manifest = read(local(owner, rel + "/plugin.json"))
    if manifest and json.loads(manifest).get("name") != b["package"]:
        raise ValueError(f"Manifesto pertence a outro pacote: {tree}")
    # An interruption may leave only the last (generated) binding. Never
    # classify a remaining script as unused without its package manifest.
    version = json.loads(manifest).get("version") if manifest else None
    scratch = local(home, "cue/legacy-cleanup") if owner == home else None
    for name in MANAGED:
        try:
            path = local(owner, rel + "/" + name)
        except ValueError:
            report["preserved"].append(str(tree / name))
            continue
        raw = read(path)
        if raw is None:
            continue
        known = name in hashes or version in (None, "0.2.3") or name == "binding.json"
        if name in hashes:
            intact = sha(raw) == hashes[name]
        else:
            intact = (version == "0.2.3" or name == "binding.json") and legacy_intact(name, raw, b)
        if known and not intact:
            report["preserved"].append(str(path))
            continue
        if not intact:
            saved = preserve(home, b["project"], str(tree), name, raw)
            report["backups"].append({"original": str(path), "backup": saved})
        def remove(actual):
            if actual != raw:
                raise ValueError(f"Arquivo alterado durante a retirada; preservado: {path}")
            return None
        edit(owner, path, remove, scratch=scratch)
        parent = path.parent
        while parent != tree.parent:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    if tree.exists():
        for folder, dirs, files in os.walk(tree, followlinks=False):
            for name in list(dirs):
                if redirected(Path(folder) / name):
                    dirs.remove(name)
                    files.append(name)
            report["preserved"].extend(str(Path(folder) / name) for name in files)
    elif owner == home:
        for parent in (tree.parent, tree.parent.parent):
            try:
                parent.rmdir()
            except OSError:
                break


def clean_checkout(home, root, item, hashes, report):
    ledger = local(root, ".git/cue-antigravity/release.json")
    ledger_bytes = read(ledger)
    receipt = json.loads(ledger_bytes) if ledger_bytes else {}
    if receipt and (not item["receipt"] or receipt.get("binding") != item["receipt"]):
        raise ValueError(f"Recibo de instalação sem vínculo correspondente: {ledger}")
    for rel, b in item["catalogs"].items():
        path = local(root, rel)
        def remove(raw):
            after = catalog_change(path, b, removing=True)(raw)
            if (after and b["marketplace"] == "cue-" + b["project"] and
                    json.loads(after) == {"name": b["marketplace"], "plugins": []}):
                return None
            return after
        edit(root, path, remove)
    config_path = local(root, ".codex/config.toml")
    def remove_activation(raw):
        remaining = remove_sections(raw, "plugins", item["activations"])
        if item["activations"] and remaining != raw and not (remaining or b"").strip() and not receipt:
            return None
        return restore_spacing(remaining, receipt.get("config_original"))
    edit(root, config_path, remove_activation)
    for rel, b in item["packages"].items():
        retire_tree(home, root, rel, b, hashes if rel == PACKAGE else {}, report)
    if receipt.get("added_exclude"):
        def remove_exclude(raw):
            if not raw:
                return raw
            lines = raw.splitlines(keepends=True)
            for i, line in enumerate(lines):
                if line.rstrip(b"\r\n") == EXCLUDE_LINE:
                    del lines[i]
                    break
            after = b"".join(lines)
            return restore_spacing(after, receipt.get("exclude_original"))
        edit(root, local(root, ".git/info/exclude"), remove_exclude)
    if ledger_bytes:
        def retire_receipt(raw):
            if raw != ledger_bytes:
                raise ValueError(f"Recibo mudou durante a retirada: {ledger}")
            return None
        edit(root, ledger, retire_receipt)


def remove_empty_registration(root):
    directory = local(root, ".git/cue-antigravity")
    lock = local(root, ".git/cue-antigravity/installer.lock")
    if directory.is_dir() and set(directory.iterdir()) == {lock} and read(lock) == b"":
        lock.unlink()
        try:
            directory.rmdir()
        except OSError:
            pass


def cleanup_legacy(home, roots=(), *, engine=True):
    """Remove verified legacy registrations. Explicit roots restrict writes to those projects."""
    from setup_cue import docker, stop_idle, verify_service
    home = Path(home).resolve(strict=True)
    selected = {Path(r).resolve() for r in roots}
    scratch = local(home, "cue/legacy-cleanup")
    results = []
    with install_lock(home, scratch=scratch):
        inventory = inventory_legacy(home, selected, engine=engine)
        for item in inventory["projects"]:
            root, project = Path(item["root"]), item["project"]
            if selected and root not in selected:
                continue
            report = {"root": str(root), "project": project, "backups": [], "preserved": [],
                      "retained_volumes": item["retained_volumes"]}
            resources = item["containers"]
            if any(r["role"] != "service" or r["root"] != str(root) for r in resources):
                raise ValueError(f"Há recurso Cue temporário, login ou registro ambíguo em {root}; aguarde sua conclusão")
            services = [verify_service(root, project, r["id"]) for r in resources]
            if any(cfg.get("personal") or cfg.get("runtime_id") for _, cfg in services):
                raise ValueError("Um serviço pessoal entrou na seleção de serviços antigos")
            current = [(info, cfg) for info, cfg in services if info["Name"].lstrip("/") !=
                       f"cue-rollback-{project}-{info['Id'][:12]}"]
            if len(current) > 1:
                raise ValueError(f"Mais de um serviço atual em {root}")
            if current or f"cue-{project}-state" in item["retained_volumes"]:
                record_preferences(home, root, project, current[0][1] if current else None)
            for info, _ in services:
                # A stopped service can still own an in-flight patch or pending cleanup.
                stop_idle(info, project)
            hashes = {}
            if item["packages"] or item["catalogs"] or item["activations"] or item["receipt"]:
                with install_lock(root):
                    ledger = read(local(root, ".git/cue-antigravity/release.json"))
                    hashes = json.loads(ledger).get("hashes", {}) if ledger else {}
                    clean_checkout(home, root, item, hashes, report)
                remove_empty_registration(root)
            profile_config = local(home, "config.toml")
            edit(home, profile_config, lambda raw: remove_sections(raw, "plugins", item["global_activations"]),
                 scratch=scratch)
            # A shared marketplace belongs to all its plugins, even when its path is a project root.
            unique = "cue-" + project
            registry = config(profile_config).get("marketplaces", {}).get(unique, {})
            if registry.get("source_type") == "local" and host_root(registry.get("source")) == root:
                catalogs = [json.loads(data) for rel in CATALOGS if (data := read(local(root, rel)))]
                if not any(c["name"] == unique and c.get("plugins") for c in catalogs):
                    edit(home, profile_config, lambda raw: remove_sections(raw, "marketplaces", [unique]), scratch=scratch)
            for rel, b in item["cache"].items():
                manifest = read(local(home, rel + "/plugin.json"))
                trusted = hashes if b == item["receipt"] and manifest and sha(manifest) == hashes.get("plugin.json") else {}
                retire_tree(home, home, rel, b, trusted, report)
            for info, _ in services:
                docker("rm", info["Id"])  # The state and profile volumes are retained.
            report["preserved"] = sorted(set(report["preserved"]))
            results.append(report)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")))
    parser.add_argument("--root", action="append", default=[], type=Path)
    parser.add_argument("--apply", action="store_true", help="Retirar as instalações antigas identificadas")
    args = parser.parse_args()
    result = (cleanup_legacy if args.apply else inventory_legacy)(args.codex_home, args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
