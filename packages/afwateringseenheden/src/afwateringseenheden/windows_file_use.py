"""Vraag Windows welke processen een bestand nog gebruiken."""

import ctypes
import os
import sys
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

_ERROR_MORE_DATA = 234
_SYNCHRONIZE = 0x00100000


class _Process(ctypes.Structure):
    _fields_ = [("pid", wintypes.DWORD), ("started", wintypes.FILETIME)]


class _Application(ctypes.Structure):
    _fields_ = [
        ("process", _Process),
        ("name", wintypes.WCHAR * 256),
        ("service", wintypes.WCHAR * 64),
        ("kind", wintypes.UINT),
        ("status", wintypes.ULONG),
        ("session", wintypes.DWORD),
        ("restartable", wintypes.BOOL),
    ]


def _runmaker_marker(process: _Process) -> str:
    started = process.started
    return rf"Local\Waterlagen.Runmaker.{process.pid}.{started.dwHighDateTime:08x}{started.dwLowDateTime:08x}"


def register_runmaker() -> Callable[[], None] | None:
    """Maak de huidige Runmaker herkenbaar tot het venster sluit."""
    if sys.platform != "win32":
        return None
    try:
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            *[ctypes.POINTER(wintypes.FILETIME)] * 4,
        ]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        current = _Process(os.getpid())
        exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(3))
        if not kernel.GetProcessTimes(
            kernel.GetCurrentProcess(),
            ctypes.byref(current.started),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        kernel.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel.CreateMutexW(None, False, _runmaker_marker(current))
        if not handle:
            return None
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
    except OSError:
        return None

    def close() -> None:
        kernel.CloseHandle(handle)

    return close


def _applications(paths: list[Path]) -> list[_Application]:
    """Lees de houders uit Windows Restart Manager."""
    if sys.platform != "win32" or not paths:
        return []
    manager = ctypes.WinDLL("rstrtmgr")
    manager.RmStartSession.argtypes = [
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
        wintypes.LPWSTR,
    ]
    manager.RmRegisterResources.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        ctypes.POINTER(wintypes.LPCWSTR),
        wintypes.UINT,
        ctypes.POINTER(_Process),
        wintypes.UINT,
        ctypes.POINTER(wintypes.LPCWSTR),
    ]
    manager.RmGetList.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(_Application),
        ctypes.POINTER(wintypes.DWORD),
    ]
    manager.RmEndSession.argtypes = [wintypes.DWORD]
    for function in (
        manager.RmStartSession,
        manager.RmRegisterResources,
        manager.RmGetList,
        manager.RmEndSession,
    ):
        function.restype = wintypes.DWORD

    session = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(33)
    if manager.RmStartSession(ctypes.byref(session), 0, key):
        return []
    try:
        files = (wintypes.LPCWSTR * len(paths))(*(str(path) for path in paths))
        if manager.RmRegisterResources(session, len(paths), files, 0, None, 0, None):
            return []
        needed, found = wintypes.UINT(), wintypes.UINT()
        reason = wintypes.DWORD()
        buffer = None
        # De lijst kan tussen beide aanroepen groeien.
        for _ in range(4):
            status = manager.RmGetList(
                session,
                ctypes.byref(needed),
                ctypes.byref(found),
                buffer,
                ctypes.byref(reason),
            )
            if status == 0:
                return list(buffer[: found.value]) if buffer is not None else []
            if status != _ERROR_MORE_DATA:
                break
            found.value = needed.value
            buffer = (_Application * found.value)()
        return []
    finally:
        manager.RmEndSession(session)


def _windows_labels(applications: list[_Application]) -> list[str]:
    if sys.platform != "win32":
        return []
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    names = set()
    for app in applications:
        handle = kernel.OpenMutexW(_SYNCHRONIZE, False, _runmaker_marker(app.process))
        if handle:
            kernel.CloseHandle(handle)
            name = (
                "deze Runmaker"
                if app.process.pid == os.getpid()
                else "een andere Runmaker"
            )
        else:
            name = " ".join((app.name or app.service).split())
            if name.casefold().startswith("qgis"):
                name = "QGIS"
        if name:
            names.add(name)
    return sorted(names, key=str.casefold)


def programs_using(path: Path) -> list[str]:
    """Noem alleen programma's die Windows bij het bestand aantreft."""
    if sys.platform != "win32":
        return []
    try:
        candidates = [
            path,
            *(Path(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")),
        ]
        existing = [
            candidate.resolve() for candidate in candidates if candidate.is_file()
        ]
        return _windows_labels(_applications(existing))
    except OSError:
        return []
