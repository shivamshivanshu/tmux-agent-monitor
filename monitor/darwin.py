"""Process facts from macOS system calls. ps joins arguments with spaces and takes tens of milliseconds per lookup."""

import os
import struct
import sys
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

PROC_PIDTBSDINFO = 3
PROC_PIDPATHINFO_MAXSIZE = 4096
CTL_KERN = 1
KERN_PROCARGS2 = 49
STOPPED = 4
ZOMBIE = 5
NO_DEVICE = -1
# struct proc_bsdinfo from <sys/proc_info.h>
BSD_INFO = struct.Struct("=12I16s32s3I3i2Q")


class BsdInfo(NamedTuple):
    status: int
    parent: int
    ruid: int
    name: str
    group: int
    device: int
    foreground: int
    start: int


@cache
def library(path: str) -> Any:
    import ctypes

    return ctypes.CDLL(path)


def info(pid: int) -> BsdInfo | None:
    import ctypes

    buffer = ctypes.create_string_buffer(BSD_INFO.size)
    query = library("/usr/lib/libproc.dylib").proc_pidinfo
    query.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    if query(pid, PROC_PIDTBSDINFO, 0, buffer, len(buffer)) != len(buffer):
        return None
    _, status, _, _, parent, _, _, ruid, _, _, _, _, name, _, _, group, _, device, foreground, _, start, _ = (
        BSD_INFO.unpack(buffer.raw))
    return BsdInfo(status, parent, ruid, os.fsdecode(name.split(b"\0", 1)[0]), group, device, foreground, start)


def arguments(pid: int) -> list[str] | None:
    import ctypes

    sysctl = library("/usr/lib/libSystem.B.dylib").sysctl
    query = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
    size = ctypes.c_size_t()
    if sysctl(query, 3, None, ctypes.byref(size), None, 0):
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(query, 3, buffer, ctypes.byref(size), None, 0):
        return None
    return parse_arguments(buffer.raw[:size.value])


def parse_arguments(raw: bytes) -> list[str] | None:
    """Layout: argument count, executable path, NUL padding, arguments, environment."""
    count = int.from_bytes(raw[:4], sys.byteorder)
    _, _, tail = raw[4:].partition(b"\0")
    args = tail.lstrip(b"\0").split(b"\0", count)
    return [os.fsdecode(arg) for arg in args[:count]] if len(args) > count else None


def executable(pid: int) -> Path | None:
    import ctypes

    buffer = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
    query = library("/usr/lib/libproc.dylib").proc_pidpath
    query.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    return Path(os.fsdecode(buffer.value)) if query(pid, buffer, len(buffer)) > 0 else None
