"""Read the current OverlayEditor panel. Never launch RTSS or write to its OSD."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
import struct
import sys
import time

from core.rtss_layout import Layout, settings
from core.winmon import read_view, rtss_clients

# RTSSSharedMemory.h, OSD slot layout v2.20+. The shared counter is a
# redraw signal for all OSD clients, not a per-sensor measurement clock.
_HEADER = struct.Struct("<10I")
_TEXT = 256 + 256 + 4096 + 262144
_CAPACITY = 32768
_OWNER = b"RTSSOverlayEditor"


def _extent(raw):
    magic, ver, _, _, _, stride, base, count, _, _ = _HEADER.unpack(raw)
    if magic != 0x52545353 or not 0x20014 <= ver < 0x30000:
        raise ValueError("Inactive RTSS or unsupported OSD, need shared memory v2.20+")
    if base < 96 or stride < _TEXT + _CAPACITY or not 2 <= count <= 64:
        raise ValueError("Invalid RTSS slot layout")
    return base + stride * count


def snapshot(name="RTSSSharedMemoryV2"):
    """Ignore other clients' text and application records. Do not claim the writer lock."""
    with read_view(name, _HEADER.size, _extent) as (copy, size):
        for attempt in range(6):
            if attempt:
                time.sleep(.002)
            header = copy(0, _HEADER.size)
            if _extent(header) != size:
                raise ValueError("RTSS slot layout changed")
            stride, base, count, frame, busy = _HEADER.unpack(header)[5:]
            if busy & 1:
                continue
            slots = [base + i * stride for i in range(1, count)]
            owners = [p for p in slots if copy(p + 256, 256).partition(b"\0")[0] == _OWNER]
            if len(owners) != 1:
                if header != copy(0, _HEADER.size):
                    continue
                raise ValueError("Expected one active RTSS OverlayEditor panel")
            offset = owners[0] + _TEXT
            payload = copy(offset, _CAPACITY)
            if payload != copy(offset, _CAPACITY) or header != copy(0, _HEADER.size):
                continue
            text, terminator, _ = payload.partition(b"\0")
            if not text or not terminator:
                raise ValueError("Empty or truncated RTSS panel")
            return frame, text
    raise RuntimeError("RTSS panel busy or changing during read")


def _stamp(path):
    st = path.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns


def _load(path):
    before = _stamp(path)
    if not path.is_file() or before[1] > 1024 * 1024:
        raise ValueError("Invalid RTSS configuration size")
    with path.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if before != _stamp(path) or len(data) != before[1]:
        raise ValueError("RTSS configuration changed while reading")
    return data, before


def _client(root):
    if root is not None:
        root = Path(root)
        if not root.is_absolute() or root.drive.startswith("\\"):
            raise ValueError("Use a local absolute --rtss-root")
        return root / "Plugins/Client"
    for folder in rtss_clients():
        if (folder / "OverlayEditor.cfg").is_file():
            return folder
    raise ValueError("No registered RTSS with OverlayEditor.cfg. Check setup or specify --rtss-root")


def _layout_path(folder, raw):
    cfg = settings(raw)
    label = cfg.get("Settings", "Layout", fallback="default.ovl").strip('"')
    try:
        label = label.encode("latin1").decode("mbcs" if sys.platform == "win32" else "utf-8")
    except UnicodeError:
        raise ValueError("Cannot decode RTSS layout name") from None
    # Follow only local layouts inside this installation. A settings file must
    # not direct the collector to a network share or an arbitrary user file.
    win = PureWindowsPath(label)
    if (win.drive.startswith("\\") or ".." in win.parts or win.suffix.lower() != ".ovl"
            or ":" in label[len(win.drive):] or "\0" in label):
        raise ValueError("Use a local .ovl inside the RTSS Overlays folder")
    parent = (folder / "Overlays").resolve()
    path = (parent / label).resolve()
    if path.drive.startswith("\\") or not path.is_relative_to(parent):
        raise ValueError("RTSS layout outside the Overlays folder")
    return path


class Reader:
    def __init__(self, options):
        folder = _client(options.get("rtss_root"))
        cfg = folder / "OverlayEditor.cfg"
        config, stamp = _load(cfg)
        path = _layout_path(folder, config)
        raw, layout_stamp = _load(path)
        self.files = ((cfg, stamp), (path, layout_stamp))
        self.layout = Layout(raw)
        self.frame = None
        self.refreshed = False
        self.last_change = None

    def read(self):
        frame, text = snapshot()
        if any(_stamp(p) != stamp for p, stamp in self.files):
            raise RuntimeError("RTSS configuration changed. Start a new segment")
        now = time.monotonic()
        if self.frame is not None and ((frame - self.frame) & 0xFFFFFFFF) >= 0x80000000:
            raise RuntimeError("RTSS OSD counter restarted. Start a new segment")
        if self.frame != frame:
            self.refreshed = self.frame is not None
            self.frame, self.last_change = frame, now
        elif now - self.last_change > 10:
            raise RuntimeError("Stale RTSS overlay. Check the panel refresh")
        return None, self.layout.decode(text)
