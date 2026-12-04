"""Durable patch application with exclusive writes and explicit recovery after interruption."""
import base64
import hashlib
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from .store import dump
from .workspace import child, conflicts, current_index, entry, is_link, writable, MAX_FILE


def saved_entry(p):
    try:
        s = p.lstat()
    except FileNotFoundError:
        return None
    if is_link(s) or not stat.S_ISREG(s.st_mode) or s.st_size > MAX_FILE:
        raise ValueError("Cópia de recuperação inesperada")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(p, flags), "rb") as stream:
        if not os.path.samestat(s, os.fstat(stream.fileno())):
            raise ValueError("Cópia de recuperação substituída")
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("Cópia de recuperação acima do limite")
    return [0o755 if s.st_mode & 0o111 else 0o644, base64.b64encode(data).decode()]


def sync_dir(path):
    if os.name == "posix":
        fd = os.open(path, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def patch_destination(root, name):
    path = child(root, name)
    if os.name != "posix":
        path.parent.mkdir(parents=True, exist_ok=True)
        yield child(root, name)
        return
    # Keep operations on the Linux service anchored to the original opened
    # parent. A replaced symlink/junction cannot redirect a subsequent rename.
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        device = os.fstat(fd).st_dev
        for part in path.relative_to(root).parts[:-1]:
            try:
                nxt = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(part, dir_fd=fd)
                nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
            if os.fstat(fd).st_dev != device:
                raise ValueError("Montagem fora do escopo")
        yield Path("/proc/self/fd") / str(fd) / path.name
    finally:
        os.close(fd)


def stage_replacement(staged, item):
    if item is None:
        return
    expected = base64.b64decode(item[1], validate=True)
    saved = saved_entry(staged)
    prefix = base64.b64decode(saved[1]) if saved is not None else b""
    if not expected.startswith(prefix):
        raise ValueError("Temporário alterado. Revise o diário antes de prosseguir")
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    flags |= os.O_APPEND if saved is not None else os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(staged, flags, 0o600), "ab") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(prefix):
            raise ValueError("Temporário substituído ou compartilhado")
        f.write(expected[len(prefix) :])
        f.flush()
        if os.name == "posix":
            os.fchmod(f.fileno(), item[0])
        os.fsync(f.fileno())
    if os.name != "posix":
        staged.chmod(item[0])
    if saved_entry(staged) != item:
        raise ValueError("Temporário incompleto. Revise o diário antes de prosseguir")


def describe_change(change):
    described = {}
    contents = []
    for key in ("before", "after"):
        item = change[key]
        raw = base64.b64decode(item[1], validate=True) if item else b""
        described[key] = {"bytes": len(raw), "mode": item[0], "sha256": hashlib.sha256(raw).hexdigest()} if item else None
        contents.append(raw)
    if any(b"\x00" in raw for raw in contents):
        described["binary"] = True
        return described
    # Locate the first changed line in linear time, including very long lines.
    left, right = (raw.splitlines() for raw in contents)
    line = 0
    while line < min(len(left), len(right)) and left[line] == right[line]:
        line += 1
    described["line"] = line + 1
    for key, lines in (("removed_preview", left), ("added_preview", right)):
        described[key] = [s[:200].decode("utf-8", "replace") for s in lines[line:line + 2]]
    return described


def compact_inspection(pid, state, delta, journal):
    summary = {}
    result = {"id": pid, "state": state, "count": len(delta), "changes": summary, "truncated": False}
    for path, change in delta.items():
        summary[path] = describe_change(change)
        if len(dump(summary).encode()) > 5400:
            del summary[path]
            result["truncated"] = True
            break
    info = {k: v for k, v in journal.items() if k != "done"}
    info["done_count"] = len(journal.get("done", []))
    result["journal"] = info
    return result


def patch_action(store, root, task, pid, action, excluded=(), full=False):
    row = store.proposal(task, pid)
    state = row["state"]
    delta = json.loads(row["delta"])
    journal = json.loads(row["journal"] or '{"done":[],"current":null}')
    if action == "inspect":
        if full:
            return {"id": pid, "state": state, "changes": delta, "journal": journal}
        return compact_inspection(pid, state, delta, journal)
    if action == "discard":
        if state not in ("pending", "discarded"):
            raise ValueError("Proposta requer revisão do estado " + state)
        store.db.execute("UPDATE proposals SET state='discarded' WHERE id=?", (pid,))
        return {"id": pid, "state": "discarded"}
    if action not in ("apply", "resume"):
        raise ValueError("Ação de proposta inválida")
    if state != ("pending" if action == "apply" else "interrupted"):
        return {"id": pid, "state": state, "journal": journal}
    original_index = json.loads(row["indices"])
    if any(not writable(n, excluded) for n in delta):
        raise ValueError("A proposta contém caminho fora do escopo atual")
    idx = current_index(root, excluded)
    bad = [n for n in delta if idx.get(n) != original_index.get(n)]
    todo = {n: c for n, c in delta.items() if n not in journal["done"] and n != journal["current"]}
    bad.extend(conflicts(root, todo, original_index, idx))
    bad.extend(n for n in journal["done"] if entry(root, n) != delta[n]["after"])
    if bad:
        return {"id": pid, "state": "conflict", "paths": sorted(set(bad)), "journal": journal}

    def record(status):
        store.db.execute(
            "UPDATE proposals SET state=?,journal=? WHERE id=?", (status, dump(journal), pid)
        )

    journal.pop("error", None)
    try:
        for n, change in delta.items():
            if n in journal["done"]:
                continue
            with patch_destination(root, n) as p:
                backup = p.with_name(".cue-backup-" + pid)
                staged = p.with_name(".cue-write-" + pid)
                before, after = change["before"], change["after"]
                if journal["current"] != n:
                    if backup.exists() or staged.exists() or backup.is_symlink() or staged.is_symlink():
                        raise ValueError("Nome reservado ocupado; arquivo preservado")
                    journal.update(
                        current=n,
                        backup=Path(n).with_name(backup.name).as_posix(),
                        staged=Path(n).with_name(staged.name).as_posix(),
                    )
                    record("applying")
                old = saved_entry(backup)
                actual = saved_entry(p)
                if old is not None and old != before:
                    raise ValueError("O original deslocado mudou. Veja o backup no diário")
                if before is not None and old is None and actual == before:
                    os.rename(p, backup)
                    sync_dir(p.parent)
                    if saved_entry(backup) != before:
                        raise ValueError("Original mudou durante a incorporação")
                    actual = saved_entry(p)
                if actual != after:
                    if actual is not None or (before is not None and saved_entry(backup) != before):
                        raise ValueError("Arquivo alterado durante a incorporação")
                    stage_replacement(staged, after)
                    os.link(staged, p)  # Exclusive; a concurrent creation survives.
                    sync_dir(p.parent)
                if saved_entry(staged) is not None:
                    if saved_entry(staged) != after:
                        raise ValueError("Temporário alterado; arquivo preservado")
                    staged.unlink()
                if saved_entry(backup) is not None:
                    if saved_entry(backup) != before:
                        raise ValueError("Backup alterado; arquivo preservado")
                    backup.unlink()
                sync_dir(p.parent)
                journal["done"].append(n)
                journal.update(current=None, backup=None, staged=None)
                record("applying")
        record("applied")
    except (ValueError, OSError) as exc:
        journal["error"] = str(exc)
        record("interrupted")
        return {"id": pid, "state": "interrupted", "journal": journal}
    return {"id": pid, "state": "applied"}
