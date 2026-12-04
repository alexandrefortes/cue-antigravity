"""Read-only project access and bounded Git evidence from a private index."""
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path, PurePosixPath

MAX_FILE = 2 * 1024 * 1024
MAX_TREE = 48 * 1024 * 1024
MAX_PATHS = 12000
RESERVED = {
    ".ssh", ".aws", ".gnupg", ".npmrc",
    ".netrc", ".pypirc", ".docker", ".gemini", ".env", ".kube", ".azure", ".gcloud",
    "credentials.json", "application_default_credentials.json",
    ".git-credentials", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".secrets",
    "secrets", "secrets.yml", "secrets.yaml", "auth.json", "kubeconfig",
}
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:AIza[\w-]{35}|gh[pousr]_[A-Za-z0-9]{30,}|ya29\.[\w.-]{20,}|AKIA[A-Z0-9]{16})"
)


class WorkspaceChanged(ValueError):
    """A recorded input no longer matches the workspace."""


CUE_PACKAGE = "plugins/cue-antigravity"
HOST_TREES = {".agents", ".codex"}


def valid_relative_path(name):
    """Validate portable path syntax before using a path or including it in a diagnostic."""
    return isinstance(name, str) and 0 < len(name) <= 1024 and all(
        part and part not in (".", "..") and not part.endswith((" ", "."))
        and not re.search(r'[\\:<>"|?*\x00-\x1f\x7f-\x9f\ud800-\udfff]', part)
        and not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", part, re.I)
        and not re.fullmatch(r"[^.]{1,6}~\d+(?:\..*)?", part)
        for part in name.split("/")
    )


def _under(name, directory):
    return name == directory or name.startswith(directory + "/")


def _own_package(name):
    return isinstance(name, str) and _under(name.casefold(), CUE_PACKAGE)


@lru_cache(maxsize=1)
def _release_paths():
    # The installer and service ship this directory. Never inventory the copy in
    # the registered checkout to decide which files it may disclose.
    release = Path(__file__).resolve().parents[1] / "plugin"
    return frozenset(
        f"{CUE_PACKAGE}/{path.relative_to(release).as_posix()}"
        for path in release.rglob("*")
        if path.is_file() and not is_link(path.lstat()) and path.name.casefold() != "binding.json"
    )


def _scope_rule(name, excluded, *, write=False, reference=False):
    if not valid_relative_path(name):
        return "caminho relativo inválido"
    folded = name.casefold()
    parts = folded.split("/")
    if any(_under(folded, path.casefold()) for path in excluded):
        return "exclusão explícita do projeto"
    if _under(folded, ".config/gcloud") or any(
        part in RESERVED or part.startswith((".env.", "credentials.", "secrets.", "terraform.tfstate"))
        or part.endswith((".pem", ".p12", ".pfx", ".key", ".tfstate", ".sqlite", ".sqlite3"))
        for part in parts
    ):
        return "caminho reservado para credenciais ou dados sensíveis"
    if any(part in (".git", ".cue") or part.startswith(".cue-") for part in parts):
        return "metadados internos protegidos do Git ou Cue"
    if parts[0] not in HOST_TREES and HOST_TREES.intersection(parts):
        return "árvore de configuração fora da raiz autorizada"
    if _under(folded, CUE_PACKAGE):
        if "binding.json" in parts[2:]:
            return "binding privado da instalação"
        if write:
            return "pacote instalado do Cue é somente leitura"
        if not reference:
            return "distribuição do Cue exige referência concreta"
        if name not in _release_paths():
            return "arquivo fora da distribuição do Cue"
    if write and (parts[0] in HOST_TREES or any(
        part in (".claude-plugin", ".codex-plugin", ".mcp.json") for part in parts
    )):
        return "configuração do host é somente leitura"
    return None


def _denied(name, rule):
    if valid_relative_path(name):
        return ValueError(f"Caminho fora do escopo: {clean_text(name)} ({rule})")
    return ValueError(f"Caminho fora do escopo ({rule})")


def _require_readable(name, excluded=(), *, reference=False):
    rule = _scope_rule(name, excluded, reference=reference)
    if rule:
        raise _denied(name, rule)


def require_writable(name, excluded=()):
    """Enforce the same write policy on new edits and persisted proposals."""
    rule = _scope_rule(name, excluded, write=True)
    if rule:
        raise _denied(name, rule)


def readable(name, excluded=()):
    """Eligible for normal project reads, discovery, Git and test archives."""
    return _scope_rule(name, excluded) is None


def discoverable(name, excluded=()):
    return readable(name, excluded)


def writable(name, excluded=()):
    return _scope_rule(name, excluded, write=True) is None


# Existing callers used this predicate to authorize mutations.
allowed = writable


def clean_text(value):
    return SECRET.sub(b"[redacted]", value.encode()).decode()


def sensitive(data):
    if not SECRET.search(data):
        return False
    # A complete escaped PEM example with at most 12 decoded bytes cannot contain a PKCS#8 key.
    without_examples = re.sub(
        rb"-----BEGIN PRIVATE KEY-----\\n[A-Za-z0-9+/=]{1,16}\\n-----END PRIVATE KEY-----",
        b"", data,
    )
    return bool(SECRET.search(without_examples))


def is_link(st):
    # Python 3.11 represents Windows junctions by their reparse attribute.
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _bounded_path(root, name):
    path = root
    parts = (None, *PurePosixPath(name).parts)
    for i, part in enumerate(parts):
        if part is not None:
            path = path / part
        try:
            st = path.lstat()
        except FileNotFoundError:
            continue
        if is_link(st) or (path != root and path.is_mount()):
            raise _denied(name, "link ou montagem fora do escopo")
        if i != len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            raise _denied(name, "componente do caminho não é diretório")
    return path


def child(root, name, *, reference=False):
    _require_readable(name, reference=reference)
    return _bounded_path(root, name)


def entry(root, name, *, reference=False):
    path = child(root, name, reference=reference)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise _denied(name, "tipo de arquivo sem suporte")
    if st.st_size > MAX_FILE:
        raise _denied(name, "tamanho acima do limite")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(st, opened):
            raise WorkspaceChanged("O arquivo mudou durante a leitura: " + name)
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise _denied(name, "tamanho acima do limite")
    if sensitive(data):
        raise _denied(name, "conteúdo sensível")
    # A replaced ancestor or file must also be detected before returning the data.
    if not os.path.samestat(opened, child(root, name, reference=reference).stat()):
        raise WorkspaceChanged("O arquivo mudou durante a leitura: " + name)
    return [0o755 if opened.st_mode & 0o111 else 0o644, base64.b64encode(data).decode()]


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _strings(raw):
    for value in raw.split(b"\0"):
        if value:
            try:
                yield value.decode()
            except UnicodeDecodeError:
                continue


@contextmanager
def _git(root, *, history=False, work_tree=None):
    meta = _bounded_path(root, ".git")
    if not meta.is_dir():
        raise ValueError("Requer repositório Git com .git local")
    with tempfile.TemporaryDirectory(prefix="cue-git-") as directory:
        shadow = Path(directory) / "git"
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SystemRoot", "TMP", "TEMP", "TMPDIR")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
                   GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1", LC_ALL="C")
        subprocess.run(["git", "init", "-q", "--bare", str(shadow)], check=True, env=env)
        if any(meta.glob("sharedindex.*")):
            raise ValueError("Índice Git dividido sem suporte")
        keys = ["index", "info/exclude"]
        if history:
            keys.extend(("HEAD", "packed-refs"))
            objects = _bounded_path(meta, "objects")
            if any((_bounded_path(meta, "objects/info/" + name)).exists()
                   for name in ("alternates", "http-alternates")):
                raise ValueError("Metadados Git externos")
            # Git reads these object files directly. Reject linked object stores.
            for path in objects.rglob("*"):
                if is_link(path.lstat()) or path.is_mount():
                    raise ValueError("Objeto Git externo")
            env["GIT_OBJECT_DIRECTORY"] = str(objects)
            refs = _bounded_path(meta, "refs")
            for path in refs.rglob("*"):
                ref = path.relative_to(meta).as_posix()
                if _bounded_path(meta, ref).is_file():
                    keys.append(ref)
        for key in keys:
            source = _bounded_path(meta, key)
            if source.is_file():
                target = shadow / key
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        env.update(GIT_DIR=str(shadow), GIT_WORK_TREE=str(work_tree or root))
        options = ["-c", "core.bare=false"]
        config = _bounded_path(meta, "config")
        permitted = {"core.ignorecase": ("true", "false")}
        if history:
            permitted.update({"core.filemode": ("true", "false"), "core.autocrlf": ("true", "false", "input"),
                              "core.eol": ("lf", "crlf", "native")})
        # Only closed scalar values. Never load includes, filters or external diff drivers.
        for key, values in permitted.items():
            setting = subprocess.run(["git", "config", "--no-includes", "--file", str(config), "--get", key],
                                     env=env, capture_output=True).stdout.strip().decode("ascii", "ignore").lower()
            if setting in values:
                options.extend(("-c", key + "=" + setting))

        def git(*args, data=None, ok=(0,)):
            result = subprocess.run(["git", *options, *args], cwd=work_tree or root, env=env, input=data, capture_output=True)
            if result.returncode not in ok:
                raise ValueError("Falha na consulta isolada ao Git: " + clean_text(result.stderr.decode(errors="replace"))[:300])
            return result.stdout

        if history:
            # The original index remains untouched. Discard the stat cache only in the private one.
            records = git("ls-files", "--stage", "-z")
            (shadow / "index").unlink(missing_ok=True)
            git("update-index", "-z", "--index-info", data=records)
        yield git


def _index(git, excluded, names=None, *, references=()):
    args = ["ls-files", "--stage", "-z"]
    if names is not None:
        args += ["--", *(":(literal)" + n for n in names)]
    result = {}
    for line in _strings(git(*args)):
        record, name = line.split("\t", 1)
        if _scope_rule(name, excluded, reference=name in references) is None:
            result[name] = record
    return result


def current_index(root, excluded=(), names=None):
    with _git(root) as git:
        return _index(git, excluded, names)


def _unsupported(record):
    return record and (not record.endswith(" 0") or not record.startswith(("100644 ", "100755 ")))


def _ignored(git, names):
    if not names:
        return set()
    data = b"".join(name.encode() + b"\0" for name in names)
    return set(_strings(git("check-ignore", "--no-index", "--stdin", "-z", data=data, ok=(0, 1))))


def _directory_items(root, folder, excluded):
    rel = folder.relative_to(root)
    directory = _bounded_path(root, rel.as_posix())
    def items(scan):
        found = []
        for item in scan:
            if discoverable((rel / item.name).as_posix(), excluded):
                try:
                    found.append((folder / item.name, item.stat(follow_symlinks=False)))
                except FileNotFoundError:
                    continue
        return found

    if os.name == "posix":
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(root, flags)
        try:
            device = os.fstat(fd).st_dev
            for part in rel.parts:
                child_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child_fd
                if os.fstat(fd).st_dev != device:
                    raise ValueError("Montagem fora do escopo")
            with os.scandir(fd) as scan:
                return items(scan)
        finally:
            os.close(fd)
    before = directory.stat()
    with os.scandir(directory) as scan:
        result = items(scan)
    if not os.path.samestat(before, _bounded_path(root, rel.as_posix()).stat()):
        raise WorkspaceChanged("Diretório substituído durante a descoberta")
    return result


def _discover(root, excluded, git, index):
    files = set()
    for name in index:
        try:
            path = child(root, name)
            if path.is_file():
                files.add(name)
        except (ValueError, FileNotFoundError, NotADirectoryError):
            continue
    folders = [root]
    while folders:
        dirs, others = {}, []
        for folder in folders:
            if folder != root:
                _bounded_path(root, folder.relative_to(root).as_posix())
                if (folder / ".git").exists():
                    continue
            for item, st in _directory_items(root, folder, excluded):
                name = item.relative_to(root).as_posix()
                if is_link(st) or item.is_mount():
                    continue
                if stat.S_ISDIR(st.st_mode):
                    dirs[name] = item
                elif name not in index and stat.S_ISREG(st.st_mode) and readable(name, excluded):
                    others.append(name)
        ignored = _ignored(git, [*dirs, *others])
        files.update(n for n in others if n not in ignored)
        if len(files) > MAX_PATHS:
            raise ValueError("Projeto excede o limite de arquivos")
        folders = [path for n, path in dirs.items() if n not in ignored]
    return sorted(files)


def _collect(root, excluded, versions=()):
    with _git(root) as git:
        index = _index(git, excluded)
        names = _discover(root, excluded, git, index)
    files, unavailable = {}, {}
    size = 0
    for name in sorted(set(names) | set(index) | set(versions)):
        _require_readable(name, excluded)
        if _unsupported(index.get(name)):
            unavailable[name] = "Tipo ou estágio do índice sem suporte"
            continue
        try:
            item = entry(root, name)
        except WorkspaceChanged:
            raise
        except ValueError as exc:
            unavailable[name] = str(exc)
            continue
        except OSError:
            unavailable[name] = str(_denied(name, "arquivo inacessível no sistema de arquivos"))
            continue
        if item is not None:
            size += len(item[1])
            if size > MAX_TREE or len(files) >= MAX_PATHS:
                raise ValueError("Snapshot excede o limite configurado")
            files[name] = item
    return {"files": files, "index": index, "unavailable": unavailable}


def _git_evidence(root, excluded, snapshot):
    # Diff only a private worktree. A directory or link swapped on the live mount
    # cannot expose unapproved bytes between the path filter and Git's own reads.
    with tempfile.TemporaryDirectory(prefix="cue-diff-") as directory:
        tree = Path(directory)
        for name, (mode, encoded) in snapshot["files"].items():
            dest = tree / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(base64.b64decode(encoded))
            dest.chmod(mode)
        with _git(root, history=True, work_tree=tree) as git:
            return _filtered_diff(git, excluded, snapshot)


def _hidden_history(git, candidates, records, changed):
    objects = {}
    hidden = set()
    for name in candidates & changed:
        for record in records:
            if name not in record:
                continue
            mode, oid = record[name]
            if mode not in ("100644", "100755"):
                hidden.add(name)
            else:
                objects.setdefault(oid, []).append(name)
    if not objects:
        return hidden
    def inspect_batch(batch):
        raw = git("cat-file", "--batch", data=b"".join(oid + b"\n" for oid, _ in batch))
        offset = 0
        for oid, size in batch:
            header = oid + b" blob " + str(size).encode() + b"\n"
            if not raw.startswith(header, offset):
                raise ValueError("O objeto Git mudou durante a conferência do histórico")
            start = offset + len(header)
            end = start + size
            if raw[end:end + 1] != b"\n":
                raise ValueError("Objeto Git incompleto")
            # A diff hunk can contain the interior of a key without its header.
            if sensitive(memoryview(raw)[start:end]):
                hidden.update(objects[oid.decode()])
            offset = end + 1
    metadata = git("cat-file", "--batch-check", data="".join(oid + "\n" for oid in objects).encode())
    batch = []
    total = 0
    for row in metadata.splitlines():
        fields = row.split()
        if len(fields) != 3 or fields[1] != b"blob" or int(fields[2]) > MAX_FILE:
            hidden.update(objects[fields[0].decode()])
            continue
        oid, size = fields[0], int(fields[2])
        if batch and (total + size > 4 * MAX_FILE or len(batch) >= 512):
            inspect_batch(batch)
            batch = []
            total = 0
        batch.append((oid, size))
        total += size
    if batch:
        inspect_batch(batch)
    return hidden


def _filtered_diff(git, excluded, snapshot):
    head = git("rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip().decode() or None
    old = {}
    if head:
        for row in _strings(git("ls-tree", "-rz", head)):
            record, name = row.split("\t", 1)
            mode, _, oid = record.split()
            old[name] = (mode, oid)
    staged = {}
    for row in _strings(git("ls-files", "--stage", "-z")):
        record, name = row.split("\t", 1)
        mode, oid, stage = record.split()
        staged[name] = (mode if stage == "0" else "conflict", oid)
    names = set(snapshot["files"]) | staged.keys() | old.keys()
    # A literal pathspec naming a former file could also select descendants
    # after a file/directory transition. Include only exact leaf names.
    directories = {str(p) for name in names for p in PurePosixPath(name).parents}
    candidates = {n for n in names - directories if readable(n, excluded) and n not in snapshot["unavailable"]}
    changed = {
        key: set(_strings(git("diff", "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv", "-z", *options)))
        for key, options in (("staged", ["--cached"]), ("unstaged", []))
    }
    hidden = _hidden_history(git, candidates, (old, staged), changed["staged"] | changed["unstaged"])
    paths = sorted(candidates - hidden)
    evidence = {"head": head, "status": "", "staged": "", "unstaged": "", "truncated": False}
    for key, names in changed.items():
        if hidden.intersection(names):
            evidence[key] = "[Diff omitido para arquivos com histórico sensível, tipo ou tamanho sem suporte]\n"
    for i in range(0, len(paths), 80):
        group = [":(literal)" + p for p in paths[i : i + 80]]
        for key, args in (
            ("status", ["status", "--short", "--no-renames", "--untracked-files=all"]),
            ("staged", ["diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--cached"]),
            ("unstaged", ["diff", "--no-renames", "--no-ext-diff", "--no-textconv"]),
        ):
            room = 64000 - len(evidence[key])
            if not room:
                evidence["truncated"] = True
                continue
            raw = git(*args, "--", *group)
            # A deleted secret (or a staged blob) can be absent from the current files.
            # Redacting a PEM header alone would leave its following lines exposed.
            if sensitive(raw):
                out = "[Diff omitido por conter dados sensíveis]\n"
            else:
                out = raw.decode(errors="replace")
            evidence[key] += out[:room]
            evidence["truncated"] |= len(out) > room
    return evidence


class ProjectView:
    def __init__(self, root, excluded=(), references=(), versions=None):
        self.root = root
        self.excluded = tuple(excluded)
        self.versions = dict(versions or {})
        self._references = [(str(r), None) for r in references]

    def add_reference(self, text, source=None):
        if isinstance(text, str):
            self._references.append((text, source))

    def _referenced(self, name):
        if name in self.versions:
            return True
        for text, source in self._references:
            candidates = [name]
            if source:
                parent = PurePosixPath(source).parent
                try:
                    candidates.append(PurePosixPath(name).relative_to(parent).as_posix())
                except ValueError:
                    pass
            for candidate in candidates:
                pattern = r"(?<![\w./-])(?:\./)?" + re.escape(candidate) + r"(?![\w/-]|\.[\w.-])"
                if re.search(pattern, text.replace("\\", "/")):
                    return True
        return False

    def discover(self):
        with _git(self.root) as git:
            return _discover(self.root, self.excluded, git, _index(git, self.excluded))

    def _open(self, name, write):
        reference = _own_package(name) and valid_relative_path(name) and self._referenced(name)
        if write:
            require_writable(name, self.excluded)
        else:
            _require_readable(name, self.excluded, reference=reference)
        child(self.root, name, reference=reference)
        with _git(self.root) as git:
            index = _index(git, self.excluded, [name], references={name} if reference else ()).get(name)
            ignored = index is None and name in _ignored(git, [name])
        if _unsupported(index):
            raise _denied(name, "tipo ou estágio do índice sem suporte")
        if ignored and write:
            raise _denied(name, "arquivo ignorado permite somente leitura")
        if ignored and not (reference or self._referenced(name)):
            raise _denied(name, "arquivo ignorado exige referência concreta")
        item = entry(self.root, name, reference=reference)
        version = {"entry": digest(item), "index": index}
        if self.versions.get(name, version) != version:
            raise WorkspaceChanged("A versão registrada mudou: " + name)
        if item is None and not write:
            raise ValueError("Arquivo indisponível: " + name)
        self.versions[name] = version
        return item

    def read(self, name):
        return self._open(name, False)

    def verify_write(self, name):
        return self._open(name, True)

    def _verify_versions(self, versions):
        if not versions:
            return
        with _git(self.root) as git:
            index = _index(git, self.excluded, references=versions)
        for name, version in versions.items():
            try:
                # A prior successful direct read authorizes rechecking that version.
                _require_readable(name, self.excluded, reference=True)
                item = entry(self.root, name, reference=True)
            except ValueError as exc:
                raise WorkspaceChanged(str(exc)) from exc
            except OSError as exc:
                raise WorkspaceChanged("Arquivo registrado indisponível: " + clean_text(name)) from exc
            if {"entry": digest(item), "index": index.get(name)} != version:
                raise WorkspaceChanged("A versão registrada mudou: " + clean_text(name))

    def verify(self):
        self._verify_versions(self.versions)

    def materialize(self):
        # Even an explicitly opened distribution file is never sent to the test
        # runner. Check its live bytes and index before releasing the final copy.
        distribution = {n: v for n, v in self.versions.items() if _own_package(n)}
        project = self.versions.keys() - distribution.keys()
        previous = _collect(self.root, self.excluded, project)
        for _ in range(2):
            current = _collect(self.root, self.excluded, project)
            if current == previous:
                for name in project:
                    observed = {"entry": digest(current["files"].get(name)), "index": current["index"].get(name)}
                    if name in current["unavailable"] or self.versions[name] != observed:
                        raise WorkspaceChanged("A versão registrada mudou: " + clean_text(name))
                self._verify_versions(distribution)
                return current
            previous = current
        raise WorkspaceChanged("A base mudou durante a captura")

    def git(self):
        return _git_evidence(self.root, self.excluded, _collect(self.root, self.excluded))


def text_page(data, line=1, column=1):
    lines = data.decode(errors="replace").splitlines() or [""]
    if (type(line) is not int or type(column) is not int or not 1 <= line <= len(lines)
            or not 1 <= column <= len(lines[line-1]) + 1):
        raise ValueError("Posição do texto inválida")
    chunks = []
    budget = 32000
    while line <= len(lines):
        prefix = f"{line}: "
        rest = budget - len(prefix) - 1
        if rest <= 0:
            break
        s = lines[line - 1]
        segment = s[column - 1:column - 1 + rest]
        chunks.append(prefix + segment)
        budget -= len(segment) + len(prefix) + 1
        column += len(segment)
        if column <= len(s):
            break
        line, column = line + 1, 1
    more = line <= len(lines)
    return {"text": "\n".join(chunks), "next_line": line if more else None,
            "next_column": column if more else None}


def capture(root, excluded=()):
    snapshot = _collect(root, excluded)
    snapshot["git"] = _git_evidence(root, excluded, snapshot)
    return snapshot


def stable_capture(root, excluded=()):
    snapshot = ProjectView(root, excluded).materialize()
    snapshot["git"] = _git_evidence(root, excluded, snapshot)
    return snapshot


def changes(before, after):
    return {
        n: {"before": before.get(n), "after": after.get(n)}
        for n in sorted(before.keys() | after.keys()) if before.get(n) != after.get(n)
    }


def conflicts(root, delta, original_index, current_index):
    return [
        n for n, change in delta.items()
        if original_index.get(n) != current_index.get(n) or entry(root, n) != change["before"]
    ]
