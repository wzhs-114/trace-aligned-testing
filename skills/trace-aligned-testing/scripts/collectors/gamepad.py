"""Receive wired DualSense gamepad input. No output reports or device control."""

from __future__ import annotations

import csv
from contextlib import ExitStack
from .usb import selector

SONY = 0x054C
PADS = {0x0CE6: "DualSense", 0x0DF2: "DualSense Edge"}
# A sequence byte can wrap through a whole lost batch. Prefer a missed edge
# to attributing a state first seen after a long host-read gap to that instant.
MAX_EDGE_INTERVAL_US = 32_000
FIELDS = ("t_us", "seq", "lx", "ly", "rx", "ry", "l2", "r2", "dpad", "buttons")
BUTTONS = ("square", "cross", "circle", "triangle",
           "l1", "r1", "l2", "r2", "create", "options", "l3", "r3",
           "ps", "touchpad", "mute", "", "fn_left", "fn_right", "paddle_left", "paddle_right")


def decode(report, product):
    """Only the normal 64-byte USB input report, never Bluetooth or generic HID."""
    if product not in PADS or len(report) != 64 or report[0] != 1:
        raise ValueError("unsupported gamepad report")
    bits = (report[8] >> 4) | report[9] << 4 | report[10] << 12
    mask = BUTTONS if product == 0x0DF2 else BUTTONS[:15]
    pressed = "|".join(name for i, name in enumerate(mask) if name and bits & (1 << i))
    return (report[7], *report[1:7], min(report[8] & 15, 8), pressed)


class Edges:
    """Treat the first report and the first after a gap as baselines."""

    def __init__(self):
        self.last = None
        self.last_us = None
        self.keys = set()
        self.gaps = 0
        self.time_gaps = 0
        self.gap = None

    def update(self, seq, buttons, tick=None):
        now = set(filter(None, buttons.split("|")))
        if not 0 <= seq < 256 or not now.issubset(BUTTONS):
            raise ValueError("invalid controller state")
        if tick is not None and self.last_us is not None and tick < self.last_us:
            raise ValueError("controller timestamps moved backwards")
        late = (tick is not None and self.last_us is not None
                and tick - self.last_us > MAX_EDGE_INTERVAL_US)
        adjacent = self.last is not None and (seq - self.last) % 256 == 1
        skipped = self.last is not None and not adjacent
        self.gap = None
        if (skipped or late) and self.last_us is not None and tick is not None:
            self.gap = {"interval_start_us": self.last_us, "host_interval_us": tick - self.last_us,
                        "sequence_gap": skipped, "time_gap": late}
        if skipped:
            self.gaps += 1
        if late:
            self.time_gaps += 1
        pressed = sorted(now - self.keys) if adjacent and not late else []
        self.last, self.last_us, self.keys = seq, tick, now
        return pressed


def _select(options):
    import hid

    wanted = selector(options)
    pads = [d for d in hid.enumerate(SONY, 0)
            if d.get("vendor_id") == SONY and d.get("product_id") in PADS
            and (d.get("usage_page"), d.get("usage"), d.get("bus_type")) == (1, 5, 1)]
    if "haptics" in (options.get("collect") or ()) and len(pads) != 1:
        # A VID:PID narrows HID only. It cannot disambiguate an audio endpoint.
        raise ValueError("leave only one supported wired controller for a paired recording")
    if wanted:
        pads = [d for d in pads if wanted == f"{SONY:04x}:{d['product_id']:04x}"]
    if len(pads) != 1:
        raise ValueError("connect exactly one matching wired DualSense or DualSense Edge")
    return hid, pads[0]


def doctor(options):
    try:
        _, pad = _select(options)
    except (ImportError, AttributeError):
        return {"available": False, "detail": "Optional hidapi with USB bus identification required"}
    except ValueError:
        return {"available": False, "detail": "Need one matching wired DualSense or DualSense Edge"}
    except OSError:
        return {"available": False, "detail": "Cannot enumerate game controller interfaces"}
    return {"available": True, "detail": PADS[pad["product_id"]] + " USB detected, read access untested",
            "usb_id": f"{SONY:04x}:{pad['product_id']:04x}"}


def run(ctx):
    if ctx.options.get("allow_gamepad") is not True:
        raise PermissionError("gamepad reads require --allow-gamepad")
    if ctx.stop.is_set():
        raise RuntimeError("gamepad capture already cancelled")
    hid, device = _select(ctx.options)
    edges = Edges()
    count = presses = 0
    with ExitStack() as cleanup:
        pad = hid.device()
        cleanup.callback(pad.close)
        pad.open_path(device["path"])
        stream = cleanup.enter_context((ctx.root / "input.csv").open("x", encoding="utf-8", newline=""))
        actions = cleanup.enter_context((ctx.root / "presses.csv").open("x", encoding="utf-8", newline=""))
        writer, buttons = csv.writer(stream), csv.writer(actions)
        writer.writerow(FIELDS)
        buttons.writerow(("t_us", "button", "input_record"))
        last = ctx.elapsed_us()
        while not ctx.stop.is_set():
            try:
                report = pad.read(65, 50)
            except OSError:
                if ctx.stop.is_set():
                    break
                ctx.warn("gamepad_read_interrupted")
                raise
            tick = ctx.elapsed_us()
            if ctx.stop.is_set():
                break
            if not report:
                if tick - last > 2_000_000:
                    ctx.warn("gamepad_silent")
                    raise TimeoutError("no USB gamepad reports")
                continue
            last = tick
            data = decode(report, device["product_id"])
            writer.writerow((tick, *data))
            count += 1
            gaps_before = edges.gaps, edges.time_gaps
            new_keys = edges.update(data[0], data[-1], tick)
            if new_keys:
                stream.flush()
            for key in new_keys:
                buttons.writerow((tick, key, count + 1))
                presses += 1
                actions.flush()
            if edges.gaps > gaps_before[0]:
                ctx.warn("gamepad_sequence_gap")
            if edges.time_gaps > gaps_before[1]:
                ctx.warn("gamepad_time_gap")
            if count == 1 or count % 128 == 0:
                stream.flush()
            if count == 1:
                ctx.ready()
    return {"files": ["input.csv", "presses.csv"], "samples": count,
            "button_presses": presses, "sequence_gaps": edges.gaps,
            "time_gaps": edges.time_gaps}
