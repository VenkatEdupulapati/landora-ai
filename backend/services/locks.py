"""Cross-process and cross-thread advisory file locking and atomic write helpers."""

from __future__ import annotations

import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from config import DATA_DIR

_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _is_pid_alive(pid: int) -> bool:
    """Return True if an OS process with the given PID is currently running."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    # STILL_ACTIVE == 259
                    return exit_code.value == 259
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _get_thread_lock(key: str) -> threading.RLock:
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def advisory_lock(lock_name: str, timeout_s: float = 300.0) -> Iterator[None]:
    """Acquire both an in-process thread lock and an inter-process lock file on disk.

    Automatically reclaims orphaned lock files whose owning OS PID has exited
    (e.g. after worker restart/crash recovery), while letting distinct AOIs run parallel.
    """
    tlock = _get_thread_lock(lock_name)
    tlock.acquire()
    lock_dir = DATA_DIR / "cache" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in lock_name)
    lock_file = lock_dir / f"{safe_name}.lock"

    fd: int | None = None
    deadline = time.monotonic() + max(5.0, timeout_s)
    try:
        while True:
            try:
                fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, f"{os.getpid()}".encode("ascii"))
                break
            except FileExistsError:
                try:
                    raw = lock_file.read_text(encoding="ascii").strip()
                    owner_pid = int(raw) if raw.isdigit() else -1
                    if owner_pid > 0 and owner_pid != os.getpid() and not _is_pid_alive(owner_pid):
                        lock_file.unlink(missing_ok=True)
                        continue
                    age = time.time() - lock_file.stat().st_mtime
                    if age > 900.0:
                        lock_file.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError(f"Timed out waiting for spatial lock '{lock_name}'.")
                time.sleep(0.08)
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                lock_file.unlink(missing_ok=True)
            except OSError:
                pass
        tlock.release()
