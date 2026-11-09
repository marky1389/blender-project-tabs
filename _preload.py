# SPDX-License-Identifier: GPL-3.0-or-later
"""Read a project and its dependencies into the OS file cache."""

import os
import stat
import sys


MAX_BYTES = 512 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024


def _open_windows(path):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE

    generic_read = 0x80000000
    share_read_write_delete = 0x01 | 0x02 | 0x04
    open_existing = 3
    file_attribute_normal = 0x80
    handle = create_file(
        path, generic_read, share_read_write_delete, None,
        open_existing, file_attribute_normal, None,
    )
    if not handle or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())

    # Transfer handle ownership to Python. Allow delete sharing as well as
    # reads and writes. Blender also stops the worker before a native save.
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except (OSError, ValueError):
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        close_handle(handle)
        raise


def _open_read_only(path):
    if os.name == "nt":
        return _open_windows(path)
    # Opening a FIFO through a replaced pathname must not block.
    return os.open(path, os.O_RDONLY | os.O_NONBLOCK)


def _warm(path, limit):
    read = 0
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return 0, False
        fd = _open_read_only(path)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
                return 0, False

            length = min(info.st_size, limit)
            buffer = memoryview(bytearray(min(CHUNK_BYTES, length)))
            with os.fdopen(fd, "rb", buffering=0, closefd=False) as project:
                while read < length:
                    count = project.readinto(buffer[:length - read])
                    if not count:
                        return read, False
                    read += count
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return read, False
    return read, True


def main(args):
    if not args or not args[0].lower().endswith(".blend"):
        return 1
    read, success = _warm(args[0], MAX_BYTES)
    if not success:
        return 1

    for dependency in args[1:]:
        if read == MAX_BYTES:
            break
        count, _success = _warm(dependency, MAX_BYTES - read)
        read += count
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
