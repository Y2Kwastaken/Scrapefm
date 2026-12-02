"""Cross-process collector lock: one collecting process at a time (``fcntl.flock``, Linux).

The flock is the source of truth; the PID written into the file is only for humans. The
kernel drops the lock when the holder exits, even after a crash, so a stale file never blocks.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path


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
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def held_elsewhere(self) -> bool:
        """True if another holder (another process, or another open of the file) has the lock."""
        if self._fd is not None:
            return False
        if self.acquire():
            self.release()
            return False
        return True
