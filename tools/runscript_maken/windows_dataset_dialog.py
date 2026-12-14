"""Open de Windows-bestandskiezer en behandel FileGDB-mappen als gegevensbron."""

import ctypes as ct
from ctypes import wintypes
from enum import IntEnum
from pathlib import Path
from uuid import UUID

Pointer = ct.c_void_p
HRESULT = ct.c_long
DWORD = wintypes.DWORD
ole = ct.windll.ole32
shell = ct.windll.shell32
CANCELLED = -2147023673
E_NOINTERFACE = -2147467262


def _guid(text):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(text).bytes_le)


FILE_OPEN = _guid("dc1c5a9c-e88a-4dde-a5a1-60f82a20aef7")
I_FILE_OPEN = _guid("d57c7288-d4ad-4768-be02-9d969532d960")
I_SHELL_ITEM = _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")
EVENTS = bytes(_guid("973510db-7d7f-452b-8975-74a85828d354"))
UNKNOWN = bytes(_guid("00000000-0000-0000-c000-000000000046"))


class DialogMethod(IntEnum):
    """Gebruik de vtable van IFileDialog uit shobjidl_core.h."""

    SHOW = 3
    SET_FILE_TYPES = 4
    ADVISE = 7
    UNADVISE = 8
    SET_FOLDER = 12
    SET_TITLE = 17
    GET_RESULT = 20
    CLOSE = 23


def _method(obj, slot, *types):
    address = ct.cast(obj, ct.POINTER(ct.POINTER(Pointer))).contents[slot]
    return ct.WINFUNCTYPE(HRESULT, Pointer, *types)(address)


def _check(hr):
    if hr < 0:
        raise OSError(f"Windows-bestandskiezer: HRESULT 0x{hr & 0xFFFFFFFF:08X}.")


def _release(obj):
    _method(obj, 2)(obj)


def _path(item):
    # IShellItem.GetDisplayName(SIGDN_FILESYSPATH); virtuele locaties hebben geen pad.
    value = Pointer()
    hr = _method(item, 5, DWORD, ct.POINTER(Pointer))(item, 0x80058000, ct.byref(value))
    if hr < 0:
        return None
    try:
        return Path(ct.wstring_at(value))
    finally:
        ole.CoTaskMemFree(value)


class _FolderEvents:
    """Rond de bestandskeuze af zodra Verkenner een .gdb-map opent."""

    def __init__(self):
        self.selected = None
        self.refs = 1

        def query(this, iid, result):
            if ct.string_at(iid, 16) in (UNKNOWN, EVENTS):
                result[0] = this
                self.refs += 1
                return 0
            result[0] = None
            return E_NOINTERFACE

        def add_ref(this):
            self.refs += 1
            return self.refs

        def release(this):
            self.refs -= 1
            return self.refs

        def folder_changing(this, dialog, item):
            path = _path(item)
            if path and path.suffix.casefold() == ".gdb" and path.is_dir():
                self.selected = path
                _method(dialog, DialogMethod.CLOSE, HRESULT)(dialog, 0)
                return 1
            return 0

        def default_response(this, dialog, item, response):
            response[0] = 0
            return 0

        simple = ct.WINFUNCTYPE(HRESULT, Pointer, Pointer)
        response = ct.WINFUNCTYPE(HRESULT, Pointer, Pointer, Pointer, ct.POINTER(DWORD))
        # IUnknown gevolgd door IFileDialogEvents, in de volgorde van de Windows SDK.
        self.callbacks = (
            ct.WINFUNCTYPE(HRESULT, Pointer, Pointer, ct.POINTER(Pointer))(query),
            ct.WINFUNCTYPE(DWORD, Pointer)(add_ref),
            ct.WINFUNCTYPE(DWORD, Pointer)(release),
            simple(lambda *_: 0),  # OnFileOk
            ct.WINFUNCTYPE(HRESULT, Pointer, Pointer, Pointer)(folder_changing),
            simple(lambda *_: 0),  # OnFolderChange
            simple(lambda *_: 0),  # OnSelectionChange
            response(default_response),  # OnShareViolation
            simple(lambda *_: 0),  # OnTypeChange
            response(default_response),  # OnOverwrite
        )
        self.vtable = (Pointer * len(self.callbacks))(
            *(ct.cast(callback, Pointer) for callback in self.callbacks)
        )
        self.interface = ct.cast(self.vtable, Pointer)


class _FileType(ct.Structure):
    _fields_ = [("name", ct.c_wchar_p), ("pattern", ct.c_wchar_p)]


def choose_dataset(*, parent, title: str, initialdir: Path) -> str:
    """Kies een SHP, GPKG of volledige FileGDB in de standaard Windows-dialoog."""
    # De Tk-hoofdthread gebruikt een single-threaded COM-apartment.
    _check(ole.CoInitializeEx(None, 2))
    dialog = Pointer()
    try:
        _check(
            ole.CoCreateInstance(
                ct.byref(FILE_OPEN), None, 1, ct.byref(I_FILE_OPEN), ct.byref(dialog)
            )
        )
        _check(_method(dialog, DialogMethod.SET_TITLE, ct.c_wchar_p)(dialog, title))
        types = _FileType("Waterverdeling (*.shp, *.gdb, *.gpkg)", "*.shp;*.gpkg;*.gdb")
        _check(
            _method(dialog, DialogMethod.SET_FILE_TYPES, DWORD, ct.POINTER(_FileType))(
                dialog, 1, ct.byref(types)
            )
        )
        folder = Pointer()
        hr = shell.SHCreateItemFromParsingName(
            ct.c_wchar_p(str(initialdir)),
            None,
            ct.byref(I_SHELL_ITEM),
            ct.byref(folder),
        )
        if hr >= 0:
            try:
                _check(
                    _method(dialog, DialogMethod.SET_FOLDER, Pointer)(dialog, folder)
                )
            finally:
                _release(folder)
        events = _FolderEvents()
        cookie = DWORD()
        _check(
            _method(dialog, DialogMethod.ADVISE, Pointer, ct.POINTER(DWORD))(
                dialog, ct.byref(events.interface), ct.byref(cookie)
            )
        )
        try:
            hr = _method(dialog, DialogMethod.SHOW, wintypes.HWND)(
                dialog, parent.winfo_id()
            )
        finally:
            _method(dialog, DialogMethod.UNADVISE, DWORD)(dialog, cookie)
        if events.selected:
            return str(events.selected)
        if hr == CANCELLED:
            return ""
        _check(hr)
        item = Pointer()
        _check(
            _method(dialog, DialogMethod.GET_RESULT, ct.POINTER(Pointer))(
                dialog, ct.byref(item)
            )
        )
        try:
            path = _path(item)
            if not path or path.suffix.lower() not in {".shp", ".gpkg"}:
                raise ValueError(
                    "Kies een .shp-bestand, een .gdb-map of een .gpkg-bestand."
                )
            return str(path)
        finally:
            _release(item)
    finally:
        if dialog:
            _release(dialog)
        ole.CoUninitialize()
