"""Prepare a private Git checkout containing only authorized project data."""
import base64
import hashlib
import os
import re
import stat
import subprocess
import zlib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from .workspace import (
    HOST_TREES, MAX_PATHS, MAX_TREE, WorkspaceChanged, _bounded_path,
    _directory_items, _discover, _git, _ignored, _scope_rule, _strings,
    digest, is_link, readable, require_writable, sensitive, valid_relative_path,
)

MAX_BLOB = 32 * 1024**2
MAX_SNAPSHOT = 512 * 1024**2
MAX_HISTORY = 10_000
FILE_MODES = ("100644", "100755")


@contextmanager
def object_reader(root, env, options):
    with subprocess.Popen(
        ["git", *options, "cat-file", "--batch"], cwd=root, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        def read(oid, expected):
            process.stdin.write(oid.encode("ascii") + b"\n")
            process.stdin.flush()
            header = process.stdout.readline(256).split()
            if len(header) != 3 or header[:2] != [oid.encode("ascii"), expected.encode("ascii")]:
                raise ValueError("Objeto Git não disponível no checkout")
            length = int(header[2])
            if length > MAX_BLOB:
                # Drain the declared object without retaining it in memory.
                remaining = length + 1
                while remaining:
                    chunk = process.stdout.read(min(remaining, 65536))
                    if not chunk:
                        raise ValueError("Objeto Git incompleto")
                    remaining -= len(chunk)
                return None
            data = process.stdout.read(length)
            if len(data) != length or process.stdout.read(1) != b"\n":
                raise ValueError("Objeto Git incompleto")
            return data

        try:
            yield read
        finally:
            process.stdin.close()
            if process.poll() is None:
                process.kill()


def path_records(rows):
    for row in _strings(rows):
        header, name = row.split("\t", 1)
        yield name, header.split()


class History:
    def __init__(self, target, algorithm, git, read, allowed):
        self.git, self.read, self.allowed = git, read, allowed
        self.objects = target / ".git" / "objects"
        self.algorithm = algorithm
        self.unsafe = set()
        self.blobs = {}
        self.written = set()
        self.total_size = 0

    def save(self, kind, data, expected=None):
        raw = f"{kind} {len(data)}\0".encode("ascii") + data
        oid = hashlib.new(self.algorithm, raw).hexdigest()
        if expected and oid != expected:
            raise ValueError("Objeto Git divergente")
        if oid not in self.written:
            self.total_size += len(raw)
            if self.total_size > MAX_SNAPSHOT:
                raise ValueError("O histórico autorizado excede o orçamento da cópia")
            path = self.objects / oid[:2] / oid[2:]
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(zlib.compress(raw))
            path.chmod(0o644)
            self.written.add(oid)
        return oid

    def check_blob(self, name, mode, oid):
        if not self.allowed(name):
            return
        if mode not in FILE_MODES:
            self.unsafe.add(name)
            return
        if oid not in self.blobs:
            data = self.read(oid, "blob")
            self.blobs[oid] = data is not None and not sensitive(data)
        if not self.blobs[oid]:
            self.unsafe.add(name)

    def tree(self, oid, prefix=""):
        data = self.read(oid, "tree")
        if data is None:
            raise ValueError("Árvore Git excede o limite de objetos")
        position = 0
        oid_size = hashlib.new(self.algorithm).digest_size
        while position < len(data):
            end = data.index(b"\0", position)
            mode, name = data[position:end].split(b" ", 1)
            position = end + 1 + oid_size
            child = data[end + 1:position]
            if len(child) != oid_size:
                raise ValueError("Árvore Git incompleta")
            try:
                path = prefix + name.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if self.allowed(path, directory=mode == b"40000"):
                yield mode, name, path, child.hex()

    def scan(self, tree, prefix="", visited=None):
        identity = (prefix, tree)
        if identity in visited:
            return
        visited.add(identity)
        for mode, _, name, oid in self.tree(tree, prefix):
            if mode == b"40000":
                self.scan(oid, name + "/", visited)
            else:
                self.check_blob(name, mode.decode("ascii"), oid)

    def copy_tree(self, oid, prefix="", memo=None):
        identity = (prefix, oid)
        if identity in memo:
            return memo[identity]
        pieces = []
        for mode, raw, name, child in self.tree(oid, prefix):
            if name in self.unsafe:
                continue
            if mode == b"40000":
                child = self.copy_tree(child, name + "/", memo)
                if child is None:
                    continue
            elif child not in self.written:
                self.save("blob", self.read(child, "blob"), child)
            pieces.append(mode + b" " + raw + b"\0" + bytes.fromhex(child))
        result = self.save("tree", b"".join(pieces)) if pieces or not prefix else None
        memo[identity] = result
        return result

    def project(self, head, staged):
        commits = self.git("rev-list", "--reverse", "--topo-order", f"--max-count={MAX_HISTORY + 1}", head
                           ).decode("ascii").split() if head else []
        if len(commits) > MAX_HISTORY:
            raise ValueError("O histórico HEAD excede o limite de commits da cópia")
        roots, visited = {}, set()
        for commit in commits:
            data = self.read(commit, "commit")
            if not data or not re.match(rb"tree [0-9a-f]+\n", data):
                raise ValueError("Commit Git inválido")
            tree = data.split(b"\n", 1)[0][5:].decode("ascii")
            roots[commit] = tree
            self.scan(tree, visited=visited)
        for name, (mode, oid, _) in staged:
            self.check_blob(name, mode, oid)
        return self.copy_commits(roots), len(commits)

    def copy_commits(self, roots):
        commits, trees = {}, {}
        for oid, tree in roots.items():
            data = self.read(oid, "commit")
            new_tree = self.copy_tree(tree, memo=trees)
            headers, _, message = data.partition(b"\n\n")
            lines = headers.split(b"\n")
            parents = [line[7:].decode("ascii") for line in lines if line.startswith(b"parent ")]
            if new_tree == tree and all(commits.get(p) == p for p in parents) and not sensitive(data):
                commits[oid] = self.save("commit", data, oid)
                continue
            safe = [b"tree " + new_tree.encode("ascii")]
            for line in lines[1:]:
                key, _, value = line.partition(b" ")
                if key == b"parent":
                    safe.append(b"parent " + commits[value.decode("ascii")].encode("ascii"))
                elif key in (b"author", b"committer", b"encoding"):
                    safe.append(line if not sensitive(line) else key + b" Cue <cue@invalid> 0 +0000")
            if sensitive(message):
                message = b"[Mensagem omitida por conter dados sensiveis]\n"
            commits[oid] = self.save("commit", b"\n".join(safe) + b"\n\n" + message)
        return commits


def signature(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns]


def read_regular(root, name):
    # POSIX services use descriptor-relative walks so replacing an ancestor
    # with a link during the snapshot cannot redirect a read.
    path = _bounded_path(root, name)
    try:
        if os.name == "posix":
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                device = os.fstat(fd).st_dev
                parts = name.split("/")
                for part in parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                    if os.fstat(fd).st_dev != device:
                        raise ValueError("montagem")
                handle = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            finally:
                os.close(fd)
        else:
            before = path.lstat()
            if is_link(before) or not stat.S_ISREG(before.st_mode):
                raise ValueError("tipo")
            handle = os.open(path, os.O_RDONLY | os.O_BINARY)
        with os.fdopen(handle, "rb") as stream:
            observed = os.fstat(stream.fileno())
            if not stat.S_ISREG(observed.st_mode) or observed.st_nlink != 1:
                raise ValueError("tipo")
            if observed.st_size > MAX_BLOB:
                raise ValueError("tamanho")
            data = stream.read(MAX_BLOB + 1)
            if len(data) > MAX_BLOB:
                raise ValueError("tamanho")
        if signature(observed) != signature(_bounded_path(root, name).lstat()):
            raise WorkspaceChanged("O workspace mudou durante a captura")
    except (FileNotFoundError, NotADirectoryError):
        return None
    return data, observed


def working_names(root, git, index, excluded, references):
    names = set(_discover(root, excluded, git, index))
    folders = [root / name for name in HOST_TREES if (root / name).is_dir() and
               not is_link((root / name).lstat()) and readable(name, excluded)]
    while folders:
        for path, meta in _directory_items(root, folders.pop(), excluded):
            name = path.relative_to(root).as_posix()
            if not is_link(meta) and not os.path.ismount(path):
                if stat.S_ISDIR(meta.st_mode) and not (path / ".git").exists():
                    folders.append(path)
                elif stat.S_ISREG(meta.st_mode):
                    names.add(name)
            if len(names) > MAX_PATHS:
                raise ValueError("Projeto excede o limite de arquivos")
    for name in references:
        if _scope_rule(name, excluded, reference=True) is None:
            names.add(name)
    return names


def file_hash(data, mode):
    return [mode, hashlib.sha256(data).hexdigest()]


class Snapshot:
    def __init__(self, root, target, excluded=(), references=()):
        self.root, self.path = root, target
        self.excluded = excluded
        self.references = frozenset(reference for reference in references if valid_relative_path(reference))
        self.files, self.index = {}, {}
        self.unavailable = Counter()

    def allowed(self, name, *, directory=False):
        rule = _scope_rule(name, self.excluded, reference=name in self.references)
        if directory and rule in ("distribuição do Cue exige referência concreta",
                                  "arquivo fora da distribuição do Cue"):
            return any(ref.startswith(name + "/") and self.allowed(ref) for ref in self.references)
        return rule is None

    def prepare(self):
        with _git(self.root, history=True, batch_reader=True) as (git, env, flags):
            head = git("rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip().decode("ascii")
            algorithm = git("rev-parse", "--show-object-format").strip().decode("ascii")
            branch = git("symbolic-ref", "-q", "HEAD", ok=(0, 1)).rstrip(b"\n")
            raw_index = git("ls-files", "--stage", "-z")
            staged = list(path_records(raw_index))
            native_flags = git("ls-files", "--stage", "--debug", "-z")
            index_flags = {
                name.decode("utf-8", errors="replace"): int(value, 16)
                for name, value in re.findall(
                    rb"(?:^|\n)[0-7]+ [0-9a-f]+ [0-3]\t([^\0]+)\0(?:[^\n]*\n){4}[^\n]*flags: ([0-9a-f]+)(?=\n)",
                    native_flags,
                )
            }
            index = {name: " ".join(meta) for name, meta in staged if self.allowed(name)}
            names = working_names(self.root, git, index, self.excluded, self.references)
            isolated_env = {k: v for k, v in env.items() if k not in
                            ("GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY")}

            def local(*args, data=None):
                subprocess.run(["git", *args], cwd=self.path, env=isolated_env,
                               input=data, check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)

            self.path.mkdir()
            local("init", "-q", "--object-format=" + algorithm)
            for flag in flags:
                if flag.startswith(("core.ignorecase=", "core.filemode=", "core.autocrlf=", "core.eol=")):
                    key, value = flag.split("=", 1)
                    local("config", key, value)
            local("config", "core.hooksPath", "/dev/null")
            with object_reader(self.root, env, flags) as read:
                history = History(self.path, algorithm, git, read, self.allowed)
                # A currently sensitive file is also excluded from previous versions.
                signatures = self.copy_working(names, history.unsafe)
                commits, count = history.project(head, staged)
                for name in history.unsafe & self.files.keys():
                    (self.path / name).unlink()
                    del self.files[name]
                self.omitted = history.unsafe.copy()
                self.unavailable["versões sensíveis, links ou objetos grandes"] += len(history.unsafe)
                entries = []
                for name, (mode, oid, stage) in staged:
                    if self.allowed(name) and name not in history.unsafe:
                        if oid not in history.written:
                            history.save("blob", read(oid, "blob"), oid)
                        entries.append(f"{mode} {oid} {stage}\t{name}\0")
                        self.index[name] = " ".join((mode, oid, stage))
                if entries:
                    local("update-index", "-z", "--index-info", data="".join(entries).encode())
                for name, attributes in index_flags.items():
                    if name not in self.index:
                        continue
                    if attributes & 0x20000000 and name in self.files:
                        local("update-index", "--force-remove", "--", name)
                        local("add", "-f", "-N", "--", ":(literal)" + name)
                    if attributes & 0x40000000:
                        local("update-index", "--skip-worktree", "--", name)
                    if attributes & 0x8000:
                        local("update-index", "--assume-unchanged", "--", name)
                self.ignored = _ignored(git, self.files)
            branch_name = branch.decode("utf-8", errors="replace")
            safe_branch = (branch_name.startswith("refs/heads/") and valid_relative_path(branch_name)
                           and not sensitive(branch))
            if safe_branch:
                local("symbolic-ref", "HEAD", branch_name)
            if head:
                local("update-ref", *([] if safe_branch else ["--no-deref"]), "HEAD", commits[head])
            ignored = "".join("/" + re.sub(r"([\\*?\[\]#! ])", r"\\\1", n) + "\n" for n in sorted(self.ignored))
            (self.path / ".git" / "info" / "exclude").write_text(ignored, encoding="utf-8")
            # Recheck the names, file identities and original index/HEAD. The
            # provider receives only the private copy after these checks.
            if working_names(self.root, git, index, self.excluded, self.references) != names or any(
                self.restat(name) != original for name, original in signatures.items()
            ):
                raise WorkspaceChanged("O workspace mudou durante a captura")
            with _git(self.root, history=True, batch_reader=True) as (current, _, _):
                if (current("ls-files", "--stage", "-z") != raw_index or
                        current("ls-files", "--stage", "--debug", "-z") != native_flags or
                        current("rev-parse", "--verify", "-q", "HEAD", ok=(0, 1)).strip().decode("ascii") != head or
                        current("symbolic-ref", "-q", "HEAD", ok=(0, 1)).rstrip(b"\n") != branch):
                    raise WorkspaceChanged("HEAD ou índice mudou durante a captura")
        self.head = head or None
        self.snapshot_head = commits.get(head)
        self.history_count = count
        self.identity = digest([self.head, self.snapshot_head, self.files, self.index, index_flags])
        return self

    def restat(self, name):
        try:
            return signature(_bounded_path(self.root, name).lstat())
        except (OSError, ValueError):
            return None

    def copy_working(self, names, hidden):
        signatures = {}
        size = 0
        for name in sorted(names):
            if not self.allowed(name):
                continue
            try:
                file = read_regular(self.root, name)
            except WorkspaceChanged:
                raise
            except (OSError, ValueError):
                self.unavailable["arquivos inacessíveis, links ou grandes"] += 1
                signatures[name] = self.restat(name)
                hidden.add(name)
                continue
            signatures[name] = signature(file[1]) if file else None
            if not file:
                continue
            data, meta = file
            if sensitive(data):
                hidden.add(name)
                continue
            size += len(data)
            if size > MAX_SNAPSHOT or len(self.files) >= MAX_PATHS:
                raise ValueError("A cópia autorizada excede o orçamento de arquivos")
            dest = self.path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            mode = 0o755 if meta.st_mode & 0o111 else 0o644
            dest.write_bytes(data)
            dest.chmod(mode)
            self.files[name] = file_hash(data, mode)
        return signatures

    def overlay(self, delta):
        for name, change in delta.items():
            require_writable(name, self.excluded)
            before = change["before"]
            entry = file_hash(base64.b64decode(before[1]), before[0]) if before else None
            if entry != self.files.get(name):
                raise WorkspaceChanged("A base da proposta mudou: " + name)
            path = self.path / name
            after = change["after"]
            if after is None:
                path.unlink()
            else:
                data = base64.b64decode(after[1], validate=True)
                if sensitive(data):
                    raise ValueError("A proposta anterior contém dados sensíveis")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(after[0])

    def development_files(self, *, test=False):
        """Read private task output, validating every change before publishing."""
        files, size = {}, 0
        for folder, dirs, names in os.walk(self.path):
            rel = Path(folder).relative_to(self.path)
            if rel == Path(".") and ".git" in dirs:
                dirs.remove(".git")
            for name in dirs + names:
                path = Path(folder) / name
                if is_link(path.lstat()) or os.path.ismount(path):
                    raise ValueError("A cópia editada contém link ou montagem não autorizada")
            for name in names:
                relative = (rel / name).as_posix()
                if not self.allowed(relative):
                    require_writable(relative, self.excluded)
                if test and not readable(relative, self.excluded):
                    continue
                item = read_regular(self.path, relative)
                if item is None:
                    raise WorkspaceChanged("A cópia editada mudou durante a coleta")
                data, meta = item
                if sensitive(data):
                    raise ValueError("A cópia editada contém dados sensíveis")
                mode = 0o755 if meta.st_mode & 0o111 else 0o644
                if not test and file_hash(data, mode) == self.files.get(relative):
                    continue
                encoded = base64.b64encode(data).decode("ascii")
                size += len(encoded)
                if size > MAX_TREE:
                    raise ValueError("A proposta ou cópia de teste excede seu limite de transferência")
                files[relative] = [mode, encoded]
        return files
