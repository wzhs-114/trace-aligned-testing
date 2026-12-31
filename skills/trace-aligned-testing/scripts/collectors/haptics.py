"""Read only the two actuator signal levels via HapticTrace's existing WASAPI engine."""

from __future__ import annotations

import csv
import math
import sys
import threading

from core import providers

FIELDS = ("t_us", "frame_count", "device_position", "status_flags",
          "left_rms", "right_rms", "left_peak", "right_peak")


def _endpoint(endpoints):
    if len(endpoints) != 1:
        raise ValueError("need one active DualSense playback endpoint")
    return endpoints[0]


def _probe_endpoint(options):
    """HapticTrace initializes STA. An embedding host can already be in an MTA."""
    try:
        engine = providers.load("haptictrace", options)
        with engine.wasapi.render_endpoints() as endpoints:
            if len(endpoints) != 1:
                return "Need exactly one active DualSense playback endpoint."
            engine.wasapi.inspect_format(endpoints[0]).require_haptics_layout()
    except ValueError:
        return "Need supported 4-channel 48 kHz DualSense layout (mask 0x33)."
    except Exception:
        return "Could not inspect the DualSense endpoint. No capture started."
    return None


def doctor(options):
    result = providers.status("haptictrace", options)
    if not result["available"]:
        return result
    result["available"] = False
    if sys.platform != "win32":
        result["detail"] = "Verified engine. Live haptic levels require Windows."
        return result
    # Do not change the caller's COM apartment. Only an outcome string crosses
    # the thread boundary. Live collection already runs in its own worker.
    replies = []
    thread = threading.Thread(target=lambda: replies.append(_probe_endpoint(options)),
                              name="haptic-preflight", daemon=True)
    thread.start()
    thread.join(timeout=5)
    if thread.is_alive() or not replies:
        return dict(result, detail="Haptic endpoint inspection did not finish. No capture started.")
    if replies[0]:
        return dict(result, detail=replies[0])
    return dict(result, available=True, detail="One compatible endpoint. Loopback and signal untested.")


def _time(ctx, qpc_100ns):
    # IAudioCaptureClient reports the first frame's QPC already scaled to
    # 100 ns. The coordinator stores raw QPC ticks. Subtract before rounding.
    return (qpc_100ns * ctx.qpc_hz - ctx.qpc0 * 10_000_000) // (10 * ctx.qpc_hz)


def _record(ctx, engine, stream):
    stream.fmt.require_haptics_layout()
    path = ctx.root / "haptics_blocks.csv"
    packets = valid = positive = omitted = 0
    previous = end_position = None
    with path.open("x", encoding="utf-8", newline="") as dest:
        writer = csv.writer(dest)
        writer.writerow(FIELDS)
        dest.flush()
        # An idle shared endpoint may send no packets until the first action.
        ctx.ready()
        while not ctx.stop.is_set():
            for packet in stream.packets():
                if ctx.stop.is_set():
                    break
                if (packet.frames <= 0 or packet.frames > stream.fmt.rate
                        or len(packet.payload) != packet.frames * stream.fmt.block_align):
                    raise ValueError("invalid haptic packet")
                packets += 1
                flags = packet.flags
                if flags & 1:
                    ctx.warn("haptic_discontinuity")
                if flags & ~3 or not packet.qpc_100ns:
                    writer.writerow(("", packet.frames, "", flags, "", "", "", ""))
                    ctx.warn("haptic_timestamp_invalid")
                    omitted += 1
                    end_position = None
                    continue
                tick = _time(ctx, packet.qpc_100ns)
                if tick < 0:
                    omitted += 1
                    ctx.warn("haptic_before_origin")
                    continue
                if tick > ctx.elapsed_us() + 10_000 or (previous is not None and tick < previous):
                    ctx.warn("haptic_clock_unreliable")
                    raise ValueError("haptic QPC is inconsistent")
                if end_position is not None and end_position != packet.device_position:
                    ctx.warn("haptic_position_gap")
                previous = tick
                end_position = packet.device_position + packet.frames
                # The upstream decoder discards the first two channels. Never save PCM.
                _, left, right = engine.signals.extract_haptics(packet.payload, stream.fmt)
                levels = (left[0], right[0], left[1], right[1])
                if not all(math.isfinite(v) and 0 <= v <= 1 for v in levels) or (flags & 2 and any(levels)):
                    ctx.warn("haptic_levels_invalid")
                    raise ValueError("inconsistent haptic levels")
                writer.writerow((tick, packet.frames, packet.device_position, flags,
                                 *(f"{value:.8f}" for value in levels)))
                positive += int(bool(left[1] or right[1]))
                valid += 1
                if valid == 1 or packets % 32 == 0:
                    dest.flush()
            ctx.stop.wait(0.002)
    if not valid:
        ctx.warn("haptic_no_timed_packets")
    elif not positive:
        ctx.warn("haptic_no_nonzero_packet")
    return {"files": [path.name], "samples": valid, "packets": packets, "omitted": omitted,
            "nonzero_packets": positive, "sample_rate_hz": stream.fmt.rate,
            "engine_version": providers.PROVIDERS["haptictrace"]["release"]}


def run(ctx):
    if ctx.options.get("allow_haptics") is not True:
        raise PermissionError("haptic observation requires --allow-haptics")
    if ctx.stop.is_set() or sys.platform != "win32" or ctx.qpc0 is None or not ctx.qpc_hz:
        raise RuntimeError("Windows QPC and a running coordinator are required")
    engine = providers.load("haptictrace", ctx.options)
    with engine.wasapi.render_endpoints() as endpoints:
        target = _endpoint(endpoints)
        engine.wasapi.inspect_format(target).require_haptics_layout()
        if ctx.stop.is_set():
            raise RuntimeError("haptic observation cancelled")
        with engine.wasapi.loopback(target) as stream:
            return _record(ctx, engine, stream)
