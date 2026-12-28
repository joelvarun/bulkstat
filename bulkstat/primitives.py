"""The three ways Windows will tell you about a file, wrapped over ctypes.

Same information, three cost structures:

    GetFileAttributesEx    one path per call, full filter stack per call
    FindFirstFileEx        one call per directory, every child comes back
    FSCTL_ENUM_USN_DATA    one pass over the volume index, every file on it

Everything here returns the same Metadata record so the three can be compared
field for field.
"""
import ctypes
import os
import time
from ctypes import wintypes

_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_BS = chr(92)
LONG_PREFIX = _BS + _BS + "?" + _BS

INVALID_HANDLE = ctypes.c_void_p(-1).value
INVALID_ATTRIBUTES = 0xFFFFFFFF

GENERIC_READ = 0x80000000
FILE_SHARE_ALL = 7
OPEN_EXISTING = 3
FIND_FIRST_EX_LARGE_FETCH = 2
FSCTL_ENUM_USN_DATA = 0x000900B3


class _FILETIME(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    @property
    def value(self):
        return (self.high << 32) | self.low


class _ATTR_DATA(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", _FILETIME), ("accessed", _FILETIME),
                ("written", _FILETIME), ("size_high", wintypes.DWORD), ("size_low", wintypes.DWORD)]


class _FIND_DATA(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("created", _FILETIME), ("accessed", _FILETIME),
                ("written", _FILETIME), ("size_high", wintypes.DWORD), ("size_low", wintypes.DWORD),
                ("reserved0", wintypes.DWORD), ("reserved1", wintypes.DWORD),
                ("name", wintypes.WCHAR * 260), ("alt_name", wintypes.WCHAR * 14)]


class _USN_ENUM_DATA(ctypes.Structure):
    _fields_ = [("start_frn", ctypes.c_ulonglong), ("low_usn", ctypes.c_longlong),
                ("high_usn", ctypes.c_longlong)]


_K32.GetFileAttributesExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p]
_K32.FindFirstFileExW.restype = wintypes.HANDLE
_K32.FindFirstFileExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                  ctypes.c_void_p, wintypes.DWORD]
_K32.FindNextFileW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_K32.FindClose.argtypes = [wintypes.HANDLE]
_K32.CreateFileW.restype = wintypes.HANDLE
_K32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_K32.CloseHandle.argtypes = [wintypes.HANDLE]
_K32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                 ctypes.c_void_p]


class Metadata:
    """What both APIs agree a file is."""

    __slots__ = ("attributes", "size", "created", "accessed", "written")

    def __init__(self, attributes, size, created, accessed, written):
        self.attributes = attributes
        self.size = size
        self.created = created
        self.accessed = accessed
        self.written = written

    def as_tuple(self):
        return (self.attributes, self.size, self.created, self.accessed, self.written)

    def __eq__(self, other):
        return isinstance(other, Metadata) and self.as_tuple() == other.as_tuple()

    def __repr__(self):
        return "Metadata(attr=0x%X, size=%d, written=%d)" % (self.attributes, self.size, self.written)


def _wide(path):
    """Long path form. Measured to cost the same as the plain form on NTFS."""
    path = os.path.normpath(path)
    return path if path.startswith(LONG_PREFIX) else LONG_PREFIX + path


def _metadata_from(record):
    return Metadata(record.attributes,
                    (record.size_high << 32) | record.size_low,
                    record.created.value, record.accessed.value, record.written.value)


def stat_path(path):
    """One GetFileAttributesEx call. Returns None if the path is gone."""
    data = _ATTR_DATA()
    if not _K32.GetFileAttributesExW(_wide(path), 0, ctypes.byref(data)):
        return None
    return _metadata_from(data)


def enumerate_directory_limited(directory, max_entries=None, large_fetch=False):
    """One FindFirstFileEx walk, abandoned after max_entries.

    Returns ({lowercased name: Metadata}, truncated). A directory's size is not
    knowable before paying for part of it, so a caller that only wants a few
    paths can cap what it is willing to spend and fall back.
    """
    found = _FIND_DATA()
    flags = FIND_FIRST_EX_LARGE_FETCH if large_fetch else 0
    handle = _K32.FindFirstFileExW(_wide(directory) + _BS + "*", 1, ctypes.byref(found), 0, None, flags)
    if handle == INVALID_HANDLE:
        return {}, False
    out = {}
    truncated = False
    try:
        while True:
            name = found.name
            if name not in (".", ".."):
                out[name.lower()] = _metadata_from(found)
                if max_entries is not None and len(out) >= max_entries:
                    truncated = bool(_K32.FindNextFileW(handle, ctypes.byref(found)))
                    break
            if not _K32.FindNextFileW(handle, ctypes.byref(found)):
                break
    finally:
        _K32.FindClose(handle)
    return out, truncated


def enumerate_directory(directory, large_fetch=False):
    """One FindFirstFileEx walk. Returns {lowercased name: Metadata}."""
    return enumerate_directory_limited(directory, None, large_fetch)[0]


def scan_volume_index(volume, buffer_bytes=1 << 18, max_records=None):
    """One pass over the volume's own file index. Returns (records, seconds).

    Used for calibration: it prices the third primitive without claiming that
    reconstructing full paths from parent references is free.
    """
    handle = _K32.CreateFileW(_BS + _BS + "." + _BS + volume + ":", GENERIC_READ, FILE_SHARE_ALL,
                              None, OPEN_EXISTING, 0, None)
    if handle == INVALID_HANDLE:
        return 0, 0.0
    request = _USN_ENUM_DATA(0, 0, 0x7FFFFFFFFFFFFFFF)
    buffer = ctypes.create_string_buffer(buffer_bytes)
    returned = wintypes.DWORD(0)
    records = 0
    started = time.perf_counter()
    try:
        while True:
            ok = _K32.DeviceIoControl(handle, FSCTL_ENUM_USN_DATA, ctypes.byref(request),
                                      ctypes.sizeof(request), buffer, buffer_bytes,
                                      ctypes.byref(returned), None)
            if not ok or returned.value <= 8:
                break
            raw = buffer.raw
            request.start_frn = int.from_bytes(raw[:8], "little")
            offset = 8
            limit = returned.value
            while offset < limit:
                length = int.from_bytes(raw[offset:offset + 4], "little")
                if length == 0:
                    break
                records += 1
                offset += length
            if max_records and records >= max_records:
                break
    finally:
        _K32.CloseHandle(handle)
    return records, time.perf_counter() - started
