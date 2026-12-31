"""Opt-in Windows smoke target. No visible UI, input, capture or disk writes."""

from __future__ import annotations

import argparse
import ctypes as c
import time
from ctypes import wintypes as w

UINT, PTR = c.c_uint, c.c_void_p


class SwapChainDesc(c.Structure):
    """DXGI_SWAP_CHAIN_DESC flattened in the native Windows field order."""

    _fields_ = [
        ("width", UINT), ("height", UINT), ("rate_num", UINT), ("rate_den", UINT),
        ("format", UINT), ("scan", UINT), ("scale", UINT), ("count", UINT),
        ("quality", UINT), ("usage", UINT), ("buffers", UINT), ("hwnd", PTR),
        ("windowed", c.c_int), ("swap", UINT), ("flags", UINT),
    ]


def method(pointer, index, *arguments):
    vtable = c.cast(pointer, c.POINTER(c.POINTER(PTR))).contents
    return c.WINFUNCTYPE(c.c_long, PTR, *arguments)(vtable[index])


def render(seconds: float):
    d3d = c.WinDLL("d3d11.dll")
    ui = c.WinDLL("user32.dll")
    create = ui.CreateWindowExW
    create.restype = w.HWND
    create.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                       c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
    ui.DestroyWindow.argtypes = (w.HWND,)
    # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW. WS_POPUP, never WS_VISIBLE.
    window = create(0x08000080, "STATIC", "", 0x80000000, 0, 0, 64, 64, None, None, None, None)
    if not window:
        raise RuntimeError("hidden test window unavailable")
    chain, device, context = PTR(), PTR(), PTR()
    try:
        desc = SwapChainDesc(64, 64, 60, 1, 28, 0, 0, 1, 0, 32, 2, window, 1, 4, 0)
        start = d3d.D3D11CreateDeviceAndSwapChain
        start.restype = c.c_long
        start.argtypes = (PTR, UINT, PTR, UINT, PTR, UINT, UINT, c.POINTER(SwapChainDesc),
                          c.POINTER(PTR), c.POINTER(PTR), PTR, c.POINTER(PTR))
        # D3D_DRIVER_TYPE_WARP uses the software renderer.
        result = start(None, 5, None, 0, None, 0, 7, c.byref(desc),
                       c.byref(chain), c.byref(device), None, c.byref(context))
        if result < 0:
            raise RuntimeError(f"D3D11 WARP unavailable ({result:#x})")
        present = method(chain, 8, UINT, UINT)
        deadline = time.monotonic() + seconds
        print("ready", flush=True)
        n = 0
        while time.monotonic() < deadline:
            if present(chain, 0, 0) < 0:
                raise RuntimeError("Present failed")
            n += 1
            # A deliberately slow interval each second gives review a known signal.
            time.sleep(0.075 if n % 50 == 0 else 0.020)
    finally:
        for obj in (context, chain, device):
            if obj:
                method(obj, 2)(obj)
        ui.DestroyWindow(window)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=12)
    args = parser.parse_args()
    if not 0 < args.seconds <= 120:
        parser.error("choose a duration greater than zero and at most 120 s")
    render(args.seconds)
