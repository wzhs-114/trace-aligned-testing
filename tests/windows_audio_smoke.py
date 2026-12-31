"""Optional Windows-only test of a private silent playback session and real meters."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import sys

TESTS = Path(__file__).resolve().parent
RUNNER = TESTS.parent / "skills/trace-aligned-testing/scripts/capture.py"
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]


class Format(c.Structure):
    _pack_ = 1
    _fields_ = [("tag", c.c_uint16), ("channels", c.c_uint16), ("rate", c.c_uint32),
                ("avg", c.c_uint32), ("align", c.c_uint16), ("bits", c.c_uint16),
                ("extra", c.c_uint16)]


class Buffer(c.Structure):
    _fields_ = [("data", c.c_void_p), ("length", c.c_uint32), ("recorded", c.c_uint32),
                ("user", c.c_size_t), ("flags", c.c_uint32), ("loops", c.c_uint32),
                ("next", c.c_void_p), ("reserved", c.c_size_t)]


@contextmanager
def silent_output():
    """Use only digital zeros. Do not read or change any system or session settings."""
    mm = c.WinDLL("winmm")
    stream = c.c_void_p()
    fmt = Format(1, 2, 48000, 192000, 4, 16, 0)
    silence = c.create_string_buffer(192000 * 30)
    header = Buffer(c.addressof(silence), len(silence))
    packet = (stream, c.byref(header), c.sizeof(header))

    def check(status):
        if status:
            raise RuntimeError(f"waveOut error {status}")

    mm.waveOutOpen.argtypes = [c.POINTER(c.c_void_p), c.c_uint, c.POINTER(Format),
                               c.c_size_t, c.c_size_t, c.c_uint]
    check(mm.waveOutOpen(c.byref(stream), 0xffffffff, c.byref(fmt), 0, 0, 0))
    try:
        check(mm.waveOutPrepareHeader(*packet))
        try:
            check(mm.waveOutWrite(*packet))
            try:
                yield
            finally:
                check(mm.waveOutReset(stream))
        finally:
            check(mm.waveOutUnprepareHeader(*packet))
    finally:
        check(mm.waveOutClose(stream))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mock-obs", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or args.out.exists():
        parser.error("requires Windows and a fresh directory")
    recorder = nullcontext()
    if args.mock_obs:
        sys.path.insert(0, str(TESTS))
        from windows_smoke import local_peer
        recorder = local_peer()
    env = {k: v for k, v in os.environ.items() if k != "OBS_WEBSOCKET_PASSWORD"}

    def run(*cmd):
        return json.loads(subprocess.check_output([*PYTHON, RUNNER, *cmd], timeout=35,
                          creationflags=subprocess.CREATE_NO_WINDOW, env=env))

    with recorder as port, silent_output():
        args_obs = ["--allow-obs", "--obs-port", str(port), "--obs-scene", "Sample",
                    "--obs-interval", "0.15"] if port else []
        sources = "process,audio,obs" if port else "process,audio"
        run("record", "--collect", sources, "--pid", str(os.getpid()), "--allow-audio",
            "--no-gpu", "--duration", "1.25", "--interval", "0.15",
            "--startup-timeout", "6", "--out", args.out, *args_obs)
    report = run("review", args.out, "--json")
    audio = run("audio", args.out, "--json")
    original = json.loads((args.out / "review.json").read_text(encoding="utf-8"))
    assert original == report
    assert audio["roles"] == report["audio"]["roles"]
    assert audio["timebase"] == ("estimated_video" if port else "session")
    assert len(audio["sessions"]) == 1 and set(audio["roles"]) == {"target"}
    target = audio["roles"]["target"]
    # Some playback paths report a small nonzero floor even on digital silence.
    assert target["valid"] >= 10 and target["missing"] == 0 and target["above"] == 0
    assert 0 <= target["max_peak"] <= audio["threshold"]
    assert report["streams"]["process.csv"]["in_measurement"] >= 2
    print(f"PASS: {target['valid']} readings below or at the threshold from one silent target. "
          f"Peak {target['max_peak']:.6g}. Offline replay matched.")


if __name__ == "__main__":
    main()
