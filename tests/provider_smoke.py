"""Opt-in compatibility check. Real provider code, synthetic inputs, no devices."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace

SCRIPTS, = (Path(__file__).resolve().parents[1] / "skills").glob("*/scripts")
sys.path.insert(0, str(SCRIPTS))
from collectors import haptics
from core import providers
from core.review import report


def feedback(root):
    engine = providers.load("haptictrace", {"haptictrace": root})
    cases = (("pcm", 16, "h", (28000, -28000, 16384, -4096)),
             ("float", 32, "f", (.88, -.88, .5, -.125)))
    for encoding, bits, code, values in cases:
        fmt = engine.signals.MixFormat(4, 48000, bits, bits // 2, 0x33, encoding, bits)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ctx = SimpleNamespace(root=folder, stop=threading.Event(), ready=lambda: None,
                                  elapsed_us=lambda: 500_000, warn=print, qpc_hz=10_000_000, qpc0=2**50)

            def packets():
                fronts_only = (*values[:2], 0, 0)
                for i, channels in enumerate((fronts_only, values, fronts_only)):
                    payload = struct.pack("<4" + code, *channels) * 480
                    yield engine.wasapi.Packet(payload, 480, 0, i * 480, ctx.qpc0 + 1_000_000 + 100_000 * i)
                ctx.stop.set()

            result = haptics._record(ctx, engine, SimpleNamespace(fmt=fmt, packets=packets))
            session = {"schema": 1, "synthetic": True, "state": "complete", "requested": ["haptics"],
                       "collectors": {"haptics": dict(result, state="stopped")},
                       "measurement": {"start_us": 90000, "end_us": 150000}}
            (folder / "session.json").write_text(json.dumps(session), encoding="utf-8")
            data = report(folder)
            assert data["events"] == 1 and result["nonzero_packets"] == 1
            event = data["windows"][0]["events"][0]
            assert (event["left_peak"], event["right_peak"], event["t_us"]) == (.5, .125, 110000)
        print(f"PASS: HapticTrace {encoding}{bits}, front channels excluded and rear levels timed.")


def audio(root):
    api = providers.load("audio_qa", {"audio_qa": root}).audio_link
    for profile in ("arknights", "endfield"):
        def proc(pid, parent, exe, args=()):
            return api.Process(pid, parent, exe, str(Path.cwd() / exe), pid, args)

        data = [proc(1, 0, api.GAMES[profile]), proc(2, 1, "PlatformProcess.exe"),
                proc(3, 2, "QtWebEngineProcess.exe",
                     ("--type=utility", "--utility-sub-type=audio.mojom.AudioService")),
                proc(4, 2, "QtWebEngineProcess.exe", ("--type=renderer",))]
        assert api.process_roles(data, profile=profile) == {1: (1, 1, "game"), 3: (1, 1, "web")}
        print(f"PASS: {profile} role selection, unrelated renderer excluded.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio-qa")
    parser.add_argument("--haptictrace")
    args = parser.parse_args()
    if not args.audio_qa and not args.haptictrace:
        parser.error("specify at least one approved local provider root")
    if args.haptictrace and os.name != "nt":
        parser.error("the actual HapticTrace WASAPI module requires Windows")
    if args.audio_qa:
        audio(args.audio_qa)
    if args.haptictrace:
        feedback(args.haptictrace)


if __name__ == "__main__":
    main()
