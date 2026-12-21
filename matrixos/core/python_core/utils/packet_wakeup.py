"""Wait for a completed packet in an already opened inbox, without reading any data."""

import ctypes
import os
import select
import struct
import time

TICK = 2.0
FALLBACK = 0.1
_IN_CLOSE_WRITE = 0x8
_IN_MOVED_TO = 0x80
_IN_Q_OVERFLOW = 0x4000
_IN_IGNORED = 0x8000
_IN_ONLYDIR = 0x01000000
_HEADER = struct.Struct("=iIII")


def _watch(directory_fd):
    libc = ctypes.CDLL(None, use_errno=True)
    init = libc.inotify_init1
    init.argtypes = [ctypes.c_int]
    init.restype = ctypes.c_int
    add = libc.inotify_add_watch
    add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    add.restype = ctypes.c_int
    fd = init(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    try:
        # Follow the proc fd reference to the pinned directory, never a user path.
        path = f"/proc/self/fd/{directory_fd}".encode("ascii")
        if add(fd, path, _IN_ONLYDIR | _IN_MOVED_TO | _IN_CLOSE_WRITE) < 0:
            raise OSError(ctypes.get_errno(), "inotify_add_watch")
        return fd
    except BaseException:
        os.close(fd)
        raise


class PacketWakeup:
    """Events are hints. Only the existing descriptor-based receiver opens files."""

    def __init__(self, directory_fd):
        self.directory_fd = directory_fd
        self.fd = None
        self.poller = select.poll()
        self.last_change = os.fstat(directory_fd).st_mtime_ns
        try:
            self.fd = _watch(directory_fd)
            self.poller.register(self.fd, select.POLLIN)
        except (OSError, AttributeError):
            self.close()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    @property
    def backend(self):
        return "inotify" if self.fd is not None else "mtime"

    def _ready(self):
        try:
            records = os.read(self.fd, 65536)
        except BlockingIOError:
            return False
        if not records:
            raise OSError("inotify closed")
        pos = 0
        ready = False
        while pos < len(records):
            _, mask, _, size = _HEADER.unpack_from(records, pos)
            pos += _HEADER.size
            name = records[pos : pos + size].rstrip(b"\0")
            pos += size
            if mask & _IN_IGNORED:
                raise OSError("inbox watch removed")
            if mask & _IN_Q_OVERFLOW:
                ready = True
            if name.startswith(b"pk_") and name.endswith(b".json"):
                ready = True
        return ready

    def wait(self, agent, deadline):
        """Wake on delivery or the maintenance deadline. Observe shutdown within 200 ms."""
        while agent.running:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            if self.fd is None:
                time.sleep(min(left, FALLBACK))
                stamp = os.fstat(self.directory_fd).st_mtime_ns
                if stamp != self.last_change:
                    self.last_change = stamp
                    return
                continue
            try:
                events = self.poller.poll(max(1, int(min(left, 0.2) * 1000)))
                if events and (
                    events[0][1] & (select.POLLERR | select.POLLHUP | select.POLLNVAL)
                ):
                    raise OSError("inbox watch failed")
                if events and self._ready():
                    return
            except OSError:
                self.close()
                agent.log(
                    "Inbox watch unavailable. Using 100 ms directory checks.",
                    level="WARNING",
                )
                return
