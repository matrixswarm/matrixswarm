"""Bounded Linux directory observations. Never follow links or write to a target."""
import hashlib
import json
import os
import re
import stat
import time
from contextlib import contextmanager

DIR = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW if hasattr(os, "O_PATH") else None
MAX_ENTRIES = 10000
MAX_BYTES = 256 * 1024 * 1024
MAX_DEPTH = 24


class ScanError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def validate_root(path):
    if (not isinstance(path, str) or len(path) > 512 or
            not re.fullmatch(r"/(?:sites/[\w.-]+/(?:public_html|releases/[\w.-]+)|(?:var|srv)/www/[\w.-]+)(?:/[\w. -]+)*", path)
            or any(p in (".", "..") for p in path.split("/"))):
        raise ScanError("INVALID_CONFIGURATION")
    return path


@contextmanager
def directory(path):
    if DIR is None:
        raise ScanError("DEPENDENCY_UNAVAILABLE")
    fd = os.open("/", DIR)
    try:
        for name in validate_root(path).split("/")[1:]:
            child = os.open(name, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def snapshot(root):
    """Return a complete snapshot or raise. A failed pass cannot erase the last good one."""
    started = time.monotonic()
    remaining = MAX_BYTES
    records = {}

    def budget():
        if time.monotonic() - started > 45:
            raise ScanError("TIMEOUT")

    def visit(fd, prefix, depth):
        nonlocal remaining
        before = os.fstat(fd)
        if depth > MAX_DEPTH or before.st_dev != device:
            raise ScanError("INVALID_CONFIGURATION")
        with os.scandir(fd) as entries:
            for entry in entries:
                budget()
                if len(records) >= MAX_ENTRIES:
                    raise ScanError("RESOURCE_LIMIT")
                name = entry.name
                relative = prefix + name
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                attrs = (info.st_mode, info.st_uid, info.st_gid)
                if info.st_dev != device:
                    raise ScanError("INVALID_CONFIGURATION")
                if stat.S_ISDIR(info.st_mode):
                    records[relative] = attrs
                    child = os.open(name, DIR, dir_fd=fd)
                    try:
                        if stamp(os.fstat(child)) != stamp(info):
                            raise ScanError("IO_FAILURE")
                        visit(child, relative + "/", depth + 1)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode):
                    if info.st_size > remaining:
                        raise ScanError("RESOURCE_LIMIT")
                    # Pin the inode before opening for data, even if the name is
                    # concurrently replaced by a device, FIFO or symbolic link.
                    handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        if stamp(os.fstat(handle)) != stamp(info):
                            raise ScanError("IO_FAILURE")
                        file_fd = os.open(f"/proc/self/fd/{handle}", os.O_RDONLY | os.O_NONBLOCK)
                    finally:
                        os.close(handle)
                    try:
                        if stamp(os.fstat(file_fd)) != stamp(info):
                            raise ScanError("IO_FAILURE")
                        digest = hashlib.sha256()
                        while True:
                            budget()
                            chunk = os.read(file_fd, min(131072, remaining + 1))
                            if not chunk:
                                break
                            remaining -= len(chunk)
                            if remaining < 0:
                                raise ScanError("RESOURCE_LIMIT")
                            digest.update(chunk)
                        if stamp(os.fstat(file_fd)) != stamp(info):
                            raise ScanError("IO_FAILURE")
                        records[relative] = (*attrs, digest.hexdigest())
                    finally:
                        os.close(file_fd)
                elif stat.S_ISLNK(info.st_mode):
                    link = os.readlink(name, dir_fd=fd)
                    records[relative] = (*attrs, hashlib.sha256(os.fsencode(link)).hexdigest())
                else:
                    records[relative] = attrs  # FIFOs, devices and sockets are never opened.
        if stamp(before) != stamp(os.fstat(fd)):
            raise ScanError("IO_FAILURE")

    with directory(root) as fd:
        initial = os.fstat(fd)
        device = initial.st_dev
        records["."] = (initial.st_mode, initial.st_uid, initial.st_gid)
        visit(fd, "", 0)
        with directory(root) as current:
            if stamp(initial) != stamp(os.fstat(current)):
                raise ScanError("IO_FAILURE")
    return records


def fingerprint(records):
    data = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def changes(old, new):
    return dict(added=sorted(new.keys() - old.keys()), removed=sorted(old.keys() - new.keys()),
                modified=sorted(k for k in new.keys() & old.keys() if old[k] != new[k]))
