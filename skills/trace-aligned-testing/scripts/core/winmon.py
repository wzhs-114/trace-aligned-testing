"""Local Windows monitor discovery and bounded read-only views. No vendor binaries."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from pathlib import Path
import sys


def rtss_clients():
    """Yield the plugin roots of registered local RTSS installations."""
    if sys.platform != "win32":
        return
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\RTSS"
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as h:
                value = winreg.QueryValueEx(h, "UninstallString")[0]
            if not isinstance(value, str):
                continue
            exe = Path(value.split('"')[1] if value.startswith('"') else value)
            if exe.is_absolute() and not exe.drive.startswith("\\"):
                yield exe.parent / "Plugins/Client"
        except (OSError, IndexError, TypeError):
            continue


@contextmanager
def read_view(name, header_size, extent):
    """Map an existing section twice: fixed header, then the validated range."""
    if sys.platform != "win32":
        raise RuntimeError("Live hardware monitoring requires Windows")
    kernel = ct.WinDLL("kernel32.dll", use_last_error=True)
    ptr, u32 = ct.c_void_p, ct.c_uint32
    kernel.OpenFileMappingW.argtypes = [u32, ct.c_int, ct.c_wchar_p]
    kernel.OpenFileMappingW.restype = ptr
    kernel.MapViewOfFile.argtypes = [ptr, u32, u32, u32, ct.c_size_t]
    kernel.MapViewOfFile.restype = ptr
    kernel.UnmapViewOfFile.argtypes = [ptr]
    kernel.CloseHandle.argtypes = [ptr]
    read_only = 4  # FILE_MAP_READ
    handle = kernel.OpenFileMappingW(read_only, 0, name)
    if not handle:
        raise RuntimeError("No readable shared memory. Check the monitor is running")

    @contextmanager
    def view(size):
        address = kernel.MapViewOfFile(handle, read_only, 0, 0, size)
        if not address:
            raise RuntimeError("Cannot map the requested monitor range")
        try:
            yield address
        finally:
            kernel.UnmapViewOfFile(address)

    try:
        with view(header_size) as address:
            size = extent(ct.string_at(address, header_size))
        if not header_size <= size <= 64 * 1024**2:
            raise ValueError("Invalid monitor extent")
        with view(size) as address:
            def copy(offset, length):
                if not address or min(offset, length) < 0 or offset + length > size:
                    raise ValueError("Monitor range out of bounds")
                return ct.string_at(address + offset, length)

            try:
                yield copy, size
            finally:
                address = None
    finally:
        kernel.CloseHandle(handle)
