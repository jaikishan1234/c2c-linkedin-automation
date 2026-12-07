"""Cross-process file locking and MS Word COM serialization helpers.

Word COM automation (via ``docx2pdf``) must never run concurrently for two
conversions. This module provides a cross-platform file lock plus an in-process
thread lock, so FastAPI worker threads and separate processes are serialized.

Nothing here terminates Word processes: the COM server is released by
``docx2pdf``/``win32com`` itself (``Quit()``), never by ``taskkill``.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

WORD_COM_THREAD_LOCK = threading.Lock()


class LockTimeoutError(Exception):
    """Raised when a file lock cannot be acquired before the timeout expires."""


def _try_lock(handle: BinaryIO) -> bool:
    """Attempt a non-blocking exclusive lock on the first byte of ``handle``."""
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(handle: BinaryIO) -> None:
    """Release a lock previously taken by :func:`_try_lock`."""
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:  # pragma: no cover - defensive, lock already released
        pass


@contextmanager
def file_lock(
    lock_path: Path,
    *,
    timeout: float = 120.0,
    poll_interval: float = 0.05,
) -> Iterator[None]:
    """Hold an exclusive cross-process lock on ``lock_path`` for the block."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")  # noqa: SIM115 - released in finally
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise LockTimeoutError(
                    f"Timed out after {timeout:.0f}s waiting for lock {lock_path}"
                )
            time.sleep(poll_interval)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


@contextmanager
def serialized_word_com(
    lock_path: Path | None = None,
    *,
    timeout: float = 120.0,
) -> Iterator[None]:
    """Serialize Word COM calls by thread and, when given a path, by process."""
    if not WORD_COM_THREAD_LOCK.acquire(timeout=timeout):
        raise LockTimeoutError(f"Timed out after {timeout:.0f}s waiting for Word COM lock")
    try:
        if lock_path is None:
            yield
        else:
            with file_lock(lock_path, timeout=timeout):
                yield
    finally:
        WORD_COM_THREAD_LOCK.release()
