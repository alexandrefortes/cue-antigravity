"""Synchronize only the Antigravity token between account and checkout volumes on Linux."""
from contextlib import ExitStack
import hashlib
import os
import re
import stat
import sys
import uuid


TOKEN = 'antigravity-oauth-token'
FOLDERS = ('.gemini', 'antigravity-cli')
LIMIT = 1024 * 1024


def directory(stack, fd, names, *, create=False):
    for name in names:
        try:
            new = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            if not create:
                return None
            os.mkdir(name, mode=0o700, dir_fd=fd)
            new = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.fchown(new, 10001, 10001)
        stack.callback(os.close, new)
        fd = new
    return fd


def read_file(fd, name):
    if fd is None:
        return None
    try:
        handle = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, 'rb') as stream:
        meta = os.fstat(handle)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not 0 < meta.st_size <= LIMIT:
            raise ValueError('Arquivo de conta inválido')
        value = stream.read(LIMIT + 1)
        if len(value) != meta.st_size:
            raise ValueError('Arquivo de conta alterado durante a leitura')
        return value


def publish(fd, name, data, *, owner=None):
    temp = '.cue-write-' + uuid.uuid4().hex
    new = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
    try:
        with os.fdopen(new, 'wb') as stream:
            if owner is not None:
                os.fchown(new, owner, owner)
            stream.write(data)
            stream.flush()
            os.fsync(new)
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass


def sync(project, phase, account='/account', home='/checkout'):
    import fcntl
    if not re.fullmatch('[0-9a-f]{24}', project) or phase not in ('prepare', 'finish'):
        raise ValueError('Sincronização de conta inválida')
    with ExitStack() as stack:
        roots = []
        for path in (account, home):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            roots.append(fd)
        shared, checkout = roots
        fcntl.flock(shared, fcntl.LOCK_EX)
        source = directory(stack, shared, FOLDERS)
        target = directory(stack, checkout, FOLDERS)
        state = directory(stack, shared, ('.cue-token-state',))
        current, local = read_file(source, TOKEN), read_file(target, TOKEN)
        base = read_file(state, project)
        if current is None and local is None:
            return  # Synthetic ACP and a new account do not require a login.
        if base and not re.fullmatch(b'[0-9a-f]{64}', base):
            raise ValueError('Registro de sincronização inválido')
        digest = lambda data: hashlib.sha256(data).hexdigest().encode() if data else None
        # A CLI can renew its token using rename. Publish only a descendant of
        # the current account token. A concurrent refresh or new login takes precedence.
        if local and base and digest(current) == base and digest(local) != base:
            publish(source, TOKEN, local, owner=10001)
            current = local
        if phase == 'prepare' and current != local:
            if current is None:
                os.unlink(TOKEN, dir_fd=target)
                os.fsync(target)
            else:
                if target is None:
                    target = directory(stack, checkout, FOLDERS, create=True)
                publish(target, TOKEN, current, owner=10001)
            local = current
        if current and current == local and digest(current) != base:
            if state is None:
                state = directory(stack, shared, ('.cue-token-state',), create=True)
            publish(state, project, digest(current))


if __name__ == '__main__':
    sync(*sys.argv[1:])
