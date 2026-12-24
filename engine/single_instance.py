"""Cross-platform single-instance guard for the GUI application."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


class SingleInstanceLock:
    """Prevent two GUI instances from controlling the same engine/input.

    Uses a named Windows mutex or an advisory ``flock``/``msvcrt`` lock file on
    other platforms.  The lock is released automatically when the process
    exits; :meth:`release` also releases it explicitly.
    """

    def __init__(self, name: str = "PhoenixMacro") -> None:
        self.name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name) or "PhoenixMacro"
        self._handle = None
        self._file = None
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        if self._acquired:
            return True
        if sys.platform == "win32":
            return self._acquire_windows()
        return self._acquire_posix()

    def _acquire_windows(self) -> bool:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, f"Local\\{self.name}")
        error = ctypes.get_last_error()
        if not handle:
            return False
        if error == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        self._acquired = True
        return True

    def _lock_path(self) -> Path:
        return Path(tempfile.gettempdir()) / f"{self.name}.lock"

    def _acquire_posix(self) -> bool:
        path = self._lock_path()
        try:
            handle = open(path, "a+", encoding="utf-8")
        except OSError:
            return False
        try:
            if sys.platform.startswith("linux") or sys.platform == "darwin":
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif sys.platform == "win32":  # pragma: no cover - handled above
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                # Fallback for platforms without a supported advisory lock:
                # honour an existing non-empty PID file heuristically.
                handle.seek(0)
                existing = handle.read().strip()
                if existing and existing.isdigit() and _pid_alive(int(existing)):
                    handle.close()
                    return False
        except OSError:
            handle.close()
            return False
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
        except OSError:
            pass
        self._file = handle
        self._acquired = True
        return True

    def release(self) -> None:
        if not self._acquired:
            return
        if self._handle is not None:
            try:
                import ctypes

                ctypes.WinDLL("kernel32").CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._file is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None
        self._acquired = False

    def __enter__(self) -> "SingleInstanceLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


__all__ = ["SingleInstanceLock"]
