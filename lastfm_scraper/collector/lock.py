"""Cross-process collector lock: one collecting process at a time (``fcntl.flock`` on Linux,
``msvcrt.locking`` on Windows).

The OS lock is the source of truth; the PID written into the file is only for humans. The
OS drops the lock when the holder exits, even after a crash, so a stale file never blocks.
On Windows ``holder_pid`` returns None, since there is no ``/proc/locks`` to read.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    # Windows byte locks are mandatory, so lock one byte well past the PID text: writing
    # and truncating the PID then never touch the locked range.
    _LOCK_OFFSET = 1 << 20

    def _lock(fd: int) -> None:
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise BlockingIOError(str(e)) from e
        finally:
            os.lseek(fd, 0, os.SEEK_SET)

    def _unlock(fd: int) -> None:
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class CollectorLock:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        """True if this object holds the lock."""
        return self._fd is not None

    def acquire(self) -> bool:
        """Take the lock without blocking. False if someone else holds it."""
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            _lock(fd)
        except BlockingIOError:
            os.close(fd)
            return False
        except BaseException:
            os.close(fd)
            raise
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode())
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        try:
            _unlock(fd)
        finally:
            os.close(fd)

    def holder_pid(self) -> int | None:
        """PID of the process holding the lock (this one included), or None. Never takes the lock.

        Read from ``/proc/locks``: the entry whose device and inode are the lock file's. On btrfs
        ``stat`` reports a per-subvolume device that ``/proc/locks`` doesn't use, so an entry that
        matches only by inode counts when its PID is the one the holder wrote into the file.
        None if the file is missing or ``/proc/locks`` can't be read."""
        try:
            st = os.stat(self.path)
            with open("/proc/locks", encoding="ascii", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            return None
        dev = (os.major(st.st_dev), os.minor(st.st_dev))
        inode_only: list[int] = []
        for line in lines:
            parts = line.split()
            # "1: FLOCK  ADVISORY  WRITE 4211 00:2e:123456 0 EOF"; blocked waiters have "->" after the number
            if len(parts) < 6 or parts[1] != "FLOCK":
                continue
            try:
                pid = int(parts[4])
                major, minor, ino = parts[5].split(":")
                entry_dev, entry_ino = (int(major, 16), int(minor, 16)), int(ino)
            except ValueError:
                continue
            if entry_ino != st.st_ino or pid <= 0:
                continue
            if entry_dev == dev:
                return pid
            inode_only.append(pid)
        if inode_only:
            try:
                written = int(self.path.read_text(encoding="ascii").strip() or 0)
            except (OSError, ValueError):
                return None
            if written in inode_only:
                return written
        return None

    def held_elsewhere(self) -> bool:
        """True if another holder (another process, or another open of the file) has the lock."""
        if self._fd is not None:
            return False
        if self.acquire():
            self.release()
            return False
        return True
