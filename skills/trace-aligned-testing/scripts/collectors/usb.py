"""Windows USB interface arrivals and removals. No bus contents or input reports."""

from __future__ import annotations

import csv
import ctypes as ct
from queue import Empty, SimpleQueue
import re
import sys
from threading import Lock
from uuid import UUID

# GUID_DEVINTERFACE_USB_DEVICE from the public Windows device interface contract.
USB_GUID = UUID("a5dcbf10-6530-11d2-901f-00c04fb951ed").bytes_le
VID_PID = re.compile(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", re.I)
CR_BUFFER_SMALL = 0x1A
U32, PTR = ct.c_uint32, ct.c_void_p


def selector(options):
    key = options.get("usb_id")
    if key is not None and not re.fullmatch("[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}", key):
        raise ValueError("usb-id must be VID:PID in four-digit hex")
    return key.lower() if key else None


def device_code(path):
    match = VID_PID.search(path)
    return ":".join(match.groups()).lower() if match else ""


class _Filter(ct.Structure):
    # CM_NOTIFY_FILTER contains four DWORDs, then a union sized for WCHAR[200].
    _fields_ = [("size", U32), ("flags", U32), ("kind", U32), ("reserved", U32),
                ("guid", ct.c_ubyte * 16), ("padding", ct.c_ubyte * 384)]


class _Interfaces:
    def __init__(self):
        if sys.platform != "win32":
            raise OSError("Windows required")
        self.lib = ct.WinDLL("cfgmgr32")
        self.guid = (ct.c_ubyte * 16).from_buffer_copy(USB_GUID)
        self.callback = ct.WINFUNCTYPE(U32, PTR, PTR, U32, PTR, U32)
        self.lib.CM_Get_Device_Interface_List_SizeW.argtypes = [ct.POINTER(U32), PTR, PTR, U32]
        self.lib.CM_Get_Device_Interface_ListW.argtypes = [PTR, PTR, PTR, U32, U32]
        self.lib.CM_Register_Notification.argtypes = [PTR, PTR, self.callback, ct.POINTER(PTR)]
        self.lib.CM_Unregister_Notification.argtypes = [PTR]
        self.handle = PTR()

    def snapshot(self):
        for _ in range(4):
            n = U32()
            if self.lib.CM_Get_Device_Interface_List_SizeW(ct.byref(n), self.guid, None, 0):
                raise OSError("USB interface count unavailable")
            buf = ct.create_unicode_buffer(n.value)
            result = self.lib.CM_Get_Device_Interface_ListW(self.guid, None, buf, n, 0)
            if result == CR_BUFFER_SMALL:
                continue
            if result:
                raise OSError("USB interface list unavailable")
            return [s for s in buf[:].split("\0") if s]
        raise OSError("USB interfaces changed repeatedly during inventory")

    def subscribe(self, notify):
        spec = _Filter()
        spec.size = ct.sizeof(spec)
        spec.guid[:] = USB_GUID

        @self.callback
        def receive(_handle, _context, action, data, size):
            # Skip CM_NOTIFY_EVENT_DATA header + GUID. Copy before Windows frees it.
            if action in (0, 1) and data and size >= 26:
                try:
                    path = ct.wstring_at(data + 24, (size - 24) // 2).partition("\0")[0]
                    notify(("arrived", "removed")[action], path)
                except Exception:
                    notify("callback_error", "")
            return 0

        self._receive = receive
        if self.lib.CM_Register_Notification(ct.byref(spec), None, receive, ct.byref(self.handle)):
            raise OSError("USB notifications unavailable")

    def close(self):
        if self.handle.value and self.lib.CM_Unregister_Notification(self.handle):
            raise OSError("failed to unregister USB notifications")


def doctor(options):
    wanted = selector(options)
    try:
        paths = _Interfaces().snapshot()
    except (OSError, AttributeError):
        return {"available": False, "detail": "Windows USB interface notifications unavailable"}
    return {"available": True, "detail": "Connection events only, no report content",
            "present": sum(not wanted or device_code(p) == wanted for p in paths)}


def run(ctx):
    wanted = selector(ctx.options)
    if ctx.stop.is_set():
        raise RuntimeError("USB observation already cancelled")
    backend = _Interfaces()
    queue = SimpleQueue()
    gate = Lock()
    accepting = True
    keys, active = {}, set()
    seen, changes = 0, 0
    dest = ctx.root / "usb.csv"

    def notify(kind, path):
        # Serialize observation time and queue order. Filter before retaining
        # links and fence callbacks at teardown, including during unregister.
        with gate:
            if not accepting or ctx.stop.is_set():
                return
            if wanted and kind != "callback_error" and device_code(path) != wanted:
                return
            queue.put((ctx.elapsed_us(), kind, path.casefold()))

    with dest.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("t_us", "event", "device", "vid_pid"))

        def emit(tick, kind, path):
            nonlocal seen, changes
            if kind == "callback_error":
                ctx.warn("usb_callback_error")
                return
            if wanted and device_code(path) != wanted:
                return
            if not path:
                return
            # The OS link, which may contain a serial number, stays in memory only.
            key = keys.setdefault(path, f"usb-{len(keys) + 1}")
            if kind == "removed":
                active.discard(key)
            else:
                active.add(key)
                if wanted and len(active) > 1:
                    ctx.warn("usb_multiple_matching_interfaces")
            # An unfiltered run retains neither a vendor nor a product model.
            writer.writerow((tick, kind, key, wanted or ""))
            seen += 1
            changes += int(kind in ("arrived", "removed"))

        backend.subscribe(notify)
        try:
            # Callbacks may fire even within subscribe(). Snapshot membership
            # cannot establish presence before an arrival we actually observed.
            early = []
            with gate:
                while not queue.empty():
                    early.append(queue.get_nowait())
                beginning = early[0][0] if early else ctx.elapsed_us()
            writer.writerow((beginning, "watch_start", "", ""))
            snapshot = backend.snapshot()
            with gate:
                while not queue.empty():
                    early.append(queue.get_nowait())
                snapshot_us = ctx.elapsed_us()
            changed = set()
            for event in early:
                emit(*event)
                changed.add(event[2])
            if changed:
                ctx.warn("usb_changed_during_inventory")
            for path in snapshot:
                if path.casefold() not in changed:
                    emit(snapshot_us, "initial", path.casefold())
            output.flush()
            ctx.ready()
            while not ctx.stop.is_set():
                try:
                    emit(*queue.get(timeout=0.05))
                    output.flush()
                except Empty:
                    pass
        finally:
            with gate:
                accepting = False
                end = ctx.elapsed_us()
            backend.close()
        while not queue.empty():
            emit(*queue.get_nowait())
        writer.writerow((end, "watch_stop", "", ""))
    if wanted and not seen:
        ctx.warn("usb_target_not_observed")
    return {"files": [dest.name], "samples": seen + 2, "unit": "rows_including_watch_bounds",
            "devices_seen": len(keys), "transitions": changes, "present_at_end": len(active)}
