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
from pathlib import Path, PurePosixPath

MAX_FILE = 2 * 1024 * 1024
MAX_TREE = 48 * 1024 * 1024
MAX_PATHS = 12000
RESERVED = {
    ".git", ".codex", ".cue", ".cue-plugin", ".ssh", ".aws", ".gnupg", ".npmrc",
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


def _eligible(name, excluded):
    if not isinstance(name, str) or not 0 < len(name) <= 1024:
        return False
    folded = name.casefold()
    for path in ("plugins/cue-antigravity", ".config/gcloud", *excluded):
        if folded == path.casefold() or folded.startswith(path.casefold() + "/"):
            return False
    return all(
        part and part not in (".", "..") and not part.endswith((" ", "."))
        and not re.search(r'[\\:<>"|?*\x00-\x1f]', part)
        and part not in RESERVED
        and not part.startswith((".env.", ".cue-", "credentials.", "secrets.", "terraform.tfstate"))
        and not part.endswith((".pem", ".p12", ".pfx", ".key", ".tfstate", ".sqlite", ".sqlite3"))
        and not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", part)
        and not re.fullmatch(r"[^.]{1,6}~\d+(?:\..*)?", part)
        for part in folded.split("/")
    )


def readable(name, excluded=()):
    if not _eligible(name, excluded):
        return False
    parts = name.casefold().split("/")
    return ".agents" not in parts or (parts[:2] == [".agents", "skills"] and ".agents" not in parts[2:])


def discoverable(name, excluded=()):
    # .agents itself can be traversed to reach shareable skill sources.
    return readable(name, excluded) or (name.casefold() == ".agents" and _eligible(name, excluded))


def writable(name, excluded=()):
    if not readable(name, excluded):
        return False
    parts = name.casefold().split("/")
    return not any(p in (".agents", ".claude-plugin", ".codex-plugin", ".mcp.json") for p in parts)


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
            raise ValueError("Link ou montagem fora do escopo: " + name)
        if i != len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            raise ValueError("Diretório fora do escopo: " + name)
    return path


def child(root, name):
    if not readable(name):
        raise ValueError("Caminho fora do escopo")
    return _bounded_path(root, name)


def entry(root, name):
    path = child(root, name)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
        raise ValueError("Tipo ou tamanho sem suporte: " + name)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(st, opened):
            raise WorkspaceChanged("O arquivo mudou durante a leitura: " + name)
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE or sensitive(data):
        raise ValueError("Arquivo sensível ou acima do limite: " + name)
    # A replaced ancestor or file must also be detected before returning the data.
    if not os.path.samestat(opened, child(root, name).stat()):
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


def _index(git, excluded, names=None):
    args = ["ls-files", "--stage", "-z"]
    if names is not None:
        args += ["--", *(":(literal)" + n for n in names)]
    result = {}
    for line in _strings(git(*args)):
        record, name = line.split("\t", 1)
        if readable(name, excluded):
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
        if not readable(name, excluded):
            raise ValueError("Caminho fora do escopo")
        if _unsupported(index.get(name)):
            unavailable[name] = "Tipo ou estágio do índice sem suporte"
            continue
        try:
            item = entry(root, name)
        except WorkspaceChanged:
            raise
        except (OSError, ValueError) as exc:
            unavailable[name] = str(exc)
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


def _filtered_diff(git, excluded, snapshot):
    head = git("rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip().decode() or None
    old = list(_strings(git("ls-tree", "-rz", "--name-only", head))) if head else []
    names = set(snapshot["files"]) | set(_strings(git("ls-files", "-z"))) | set(old)
    # A literal pathspec naming a former file could also select descendants
    # after a file/directory transition. Include only exact leaf names.
    directories = {str(p) for name in names for p in PurePosixPath(name).parents}
    paths = sorted(n for n in names - directories if readable(n, excluded) and n not in snapshot["unavailable"])
    evidence = {"head": head, "status": "", "staged": "", "unstaged": "", "truncated": False}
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
        predicate = writable if write else readable
        if not predicate(name, self.excluded):
            raise ValueError("Caminho fora do escopo")
        child(self.root, name)
        with _git(self.root) as git:
            index = _index(git, self.excluded, [name]).get(name)
            ignored = index is None and name in _ignored(git, [name])
        if _unsupported(index):
            raise ValueError("Tipo ou estágio do índice sem suporte: " + name)
        if ignored and (write or not self._referenced(name)):
            raise ValueError("Arquivo ignorado requer referência concreta e permite somente leitura")
        item = entry(self.root, name)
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

    def verify(self):
        if not self.versions:
            return
        with _git(self.root) as git:
            index = _index(git, self.excluded)
        for name, version in self.versions.items():
            try:
                if not readable(name, self.excluded):
                    raise ValueError("Caminho fora do escopo")
                item = entry(self.root, name)
            except (ValueError, OSError) as exc:
                raise WorkspaceChanged("Arquivo registrado indisponível: " + name) from exc
            if {"entry": digest(item), "index": index.get(name)} != version:
                raise WorkspaceChanged("A versão registrada mudou: " + name)

    def materialize(self):
        previous = _collect(self.root, self.excluded, self.versions)
        for _ in range(2):
            current = _collect(self.root, self.excluded, self.versions)
            if current == previous:
                for name, version in self.versions.items():
                    observed = {"entry": digest(current["files"].get(name)), "index": current["index"].get(name)}
                    if name in current["unavailable"] or version != observed:
                        raise WorkspaceChanged("A versão registrada mudou: " + name)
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
