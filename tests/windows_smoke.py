"""Manual Windows smoke test. Records only a disposable hidden rendering target.

Real frame and process counters. Optional USB connection metadata and a simulated
local OBS endpoint. Never connects to a real recorder or launches a game.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading
import time

TESTS = Path(__file__).resolve().parent
RUNNER = TESTS.parent / "skills" / "trace-aligned-testing" / "scripts" / "capture.py"
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]


@contextmanager
def render_target():
    process = subprocess.Popen([*PYTHON, str(TESTS / "warp_target.py"), "--seconds", "75"],
                               creationflags=subprocess.CREATE_NO_WINDOW,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    ready = Queue()
    threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True).start()
    try:
        if ready.get(timeout=10).strip() != b"ready":
            raise RuntimeError("could not initialize the hidden WARP target")
        yield process.pid
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
        process.stdout.close()


@contextmanager
def local_peer():
    sys.path.insert(0, str(TESTS))
    from test_obs import Peer
    from websockets.sync.server import serve

    class ClockPeer(Peer):
        start = None

        def status(self):
            if not self.active:
                return {"outputActive": False}
            if self.start is None:
                self.start = time.monotonic()
            return {"outputActive": True, "outputPaused": False,
                    "outputDuration": int(1000 * (time.monotonic() - self.start))}

    peer = ClockPeer("open", None)
    with serve(peer.serve, "127.0.0.1", 0, open_timeout=2, close_timeout=1) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.socket.getsockname()[1]
        finally:
            server.shutdown()
            thread.join(3)
    if any(peer.requests.count(method) != 1 for method in ("StartRecord", "StopRecord")):
        raise RuntimeError("expected exactly one start and stop on mock OBS")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True, help="a new local folder")
    cli.add_argument("--presentmon", type=Path, help="optional absolute trusted PresentMon console path")
    cli.add_argument("--with-usb", action="store_true", help="include real anonymized interface notifications")
    cli.add_argument("--mock-obs", action="store_true", help="use a loopback test peer, needs websockets>=15")
    args = cli.parse_args()
    if os.name != "nt" or args.out.exists():
        cli.error("run on Windows with a new output path")
    env = {k: v for k, v in os.environ.items() if k != "OBS_WEBSOCKET_PASSWORD"}
    with render_target() as pid, (local_peer() if args.mock_obs else nullcontext()) as port:
        sources, extra = ["frames", "process"], []
        if args.presentmon:
            extra.extend(["--presentmon", str(args.presentmon)])
        if args.with_usb:
            sources.append("usb")
        if port:
            sources.append("obs")
            extra.extend(["--obs-port", str(port), "--allow-obs", "--obs-scene", "Sample",
                          "--obs-interval", "0.15"])
        process = subprocess.run(
            [*PYTHON, RUNNER, "record", "--pid", str(pid), "--duration", "3.35",
             "--collect", ",".join(sources), "--interval", "0.15", "--before", "0.25",
             "--after", "0.25", "--out", args.out, *extra],
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=85, env=env,
        )
        if process.returncode:
            return process.returncode
    initial = json.loads((args.out / "review.json").read_text(encoding="utf-8"))
    replay = subprocess.check_output([*PYTHON, RUNNER, "review", args.out, "--json"],
                                     creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, env=env)
    if json.loads(replay) != initial:
        raise RuntimeError("offline replay did not reproduce the report")
    if initial["timebase"] != ("estimated_video" if port else "session"):
        raise RuntimeError("time base not usable")
    candidates = [w for w in initial["windows"] if any(e["kind"] == "slow_frame" for e in w["events"])]
    if len(candidates) < 2 or not all("process.csv" in w["context"] for w in candidates):
        raise RuntimeError("could not isolate two timed stalls with process evidence")
    print(f"PASS: {len(candidates)} slow-frame windows have process data. Offline replay matched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
