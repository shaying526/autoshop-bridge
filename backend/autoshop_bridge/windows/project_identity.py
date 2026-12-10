"""Exact HCP ownership evidence for the observed abbreviated V4.12 caption."""

import ctypes
from ctypes import wintypes as w
import re
import stat
import weakref


def abbreviated_title_matches(title, directory):
    match = re.fullmatch(r"AutoShop V4\.12\.0\.3  (.+) - \[.+\]", title)
    if match is None:
        return False
    visible = match[1]
    left, marker, right = visible.partition("...")
    path = str(directory).casefold()
    return bool(marker and left and right and "..." not in right
                and len(path) > len(left) + len(right)
                and path.startswith(left.casefold()) and path.endswith(right.casefold()))


def unique_hcp(directory):
    if directory.resolve(strict=True) != directory:
        return None
    paths = [path for path in directory.iterdir() if path.suffix.lower() == ".hcp" and path.is_file()]
    if len(paths) != 1:
        return None
    path = paths[0]
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        return None
    return path, info.st_dev, info.st_ino


class _UniqueProcess(ctypes.Structure):
    _fields_ = [("pid", w.DWORD), ("start", w.FILETIME)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", _UniqueProcess), ("app", w.WCHAR * 256), ("service", w.WCHAR * 64),
                ("type", ctypes.c_int), ("status", w.ULONG), ("session", w.DWORD), ("restartable", w.BOOL)]


class HcpOwners:
    """Register one file once. Query fresh owners for every identity check."""

    def __init__(self, file_identity):
        self.file_identity = file_identity
        path, _, _ = file_identity
        rm = ctypes.WinDLL("RstrtMgr.dll", use_last_error=True)
        rm.RmStartSession.argtypes = [ctypes.POINTER(w.DWORD), w.DWORD, w.LPWSTR]
        rm.RmRegisterResources.argtypes = [w.DWORD, w.UINT, ctypes.POINTER(w.LPCWSTR), w.UINT,
                                           ctypes.POINTER(_UniqueProcess), w.UINT, ctypes.POINTER(w.LPCWSTR)]
        rm.RmGetList.argtypes = [w.DWORD, ctypes.POINTER(w.UINT), ctypes.POINTER(w.UINT),
                                ctypes.POINTER(_ProcessInfo), ctypes.POINTER(w.DWORD)]
        rm.RmEndSession.argtypes = [w.DWORD]
        self.handle = w.DWORD()
        key = ctypes.create_unicode_buffer(33)
        error = rm.RmStartSession(ctypes.byref(self.handle), 0, key)
        if error:
            raise OSError(error, "Cannot start an HCP ownership query.")
        close = weakref.finalize(self, rm.RmEndSession, self.handle)
        try:
            resources = (w.LPCWSTR * 1)(str(path))
            error = rm.RmRegisterResources(self.handle, 1, resources, 0, None, 0, None)
            if error:
                raise OSError(error, "Cannot register the exact HCP path for ownership observation.")
        except BaseException:
            close()
            raise
        self._list = rm.RmGetList

    def sole_owner(self):
        required, count, reasons = w.UINT(), w.UINT(1), w.DWORD()
        process = _ProcessInfo()
        result = self._list(self.handle, ctypes.byref(required), ctypes.byref(count),
                            ctypes.byref(process), ctypes.byref(reasons))
        if result != 0 or count.value != 1:
            return None
        identity = process.process
        return identity.pid, identity.start.dwHighDateTime << 32 | identity.start.dwLowDateTime
