# Check the Windows capture path

Run from a repository checkout with Python 3.10+. Every live trial needs a fresh output directory. The examples below use `runs/`, which Git ignores. Keep these folders private.

## 1. Verify replay anywhere

```sh
python -I -B -m unittest discover -s tests
python -I -B -S skills/trace-aligned-testing/scripts/capture.py review examples/joined
python -I -B -S skills/trace-aligned-testing/scripts/capture.py review examples/controller
python -I -B -S skills/trace-aligned-testing/scripts/capture.py controller examples/controller --window-ms 24
```

- [Combined signals](../examples/joined) should give two windows totaling 1.660 seconds on the simulated video clock. A USB removal and a slow frame overlap. Their ordering cannot establish a cause.
- [Controller](../examples/controller) should give two confirmed presses and one report gap. Records 4 and 5 of `input.csv` are 40 ms apart despite consecutive sequence numbers. The circle button is already down in record 5. Its press time is unknown. The watcher saw no removal. Check `report_gaps`, `haptic_coverage` and `video_candidates`. There is no recording clock for this example.
- The offline commands run with site packages disabled. The test suite uses synthetic data and skips optional WebSocket cases when the dependency is missing. It never starts the manual rendering trial.

## 2. Exercise Windows frame and process recording

Use a Windows desktop session with D3D11 WARP and a trusted [PresentMon console](../skills/trace-aligned-testing/references/frames.md). The runner can locate two verified builds bundled with RTSS. Otherwise add `--presentmon "C:\Tools\PresentMon-2.6.0-x64.exe"` with the absolute path to your own trusted console.

```sh
python -I -B tests/windows_smoke.py --out runs/warp-01
```

[The target](../tests/warp_target.py) uses a hidden 64 × 64 swap chain and Windows software rendering. It requests a 20 ms sleep between calls and a 75 ms sleep after every 50th call. PresentMon and the Windows process counters observe this disposable PID. No game, screen recording, global keyboard capture or driver installation is involved.

[The test](../tests/windows_smoke.py) checks for at least two separate slow-frame windows with process evidence during a 3.35 second measurement. It reruns the offline review and compares the entire result with `review.json`. Timing varies with the scheduler. Keep `session.json` and inspect the warnings even on success. A desktop machine under load may introduce additional slow frames or merge windows.

## 3. Optionally exercise two more interfaces

```sh
python -I -B tests/windows_smoke.py --out runs/warp-02 --mock-obs --with-usb
```

- `--mock-obs` uses `websockets>=15` and an ephemeral IPv4 loopback test server. It checks for exactly one start and stop and an advancing recorder clock. It never calls the operator's OBS. Expect `estimated_video` and `video_unverified`. No video is produced.
- `--with-usb` requests a real Windows USB device-interface inventory and notification subscription. Device aliases last for one run. No device payload, serial number or model ID is written by this unfiltered watcher. An unchanged inventory tests the subscription lifecycle only.
- Both switches are optional and independent. Neither enables system-wide USB transfer tracing or WPR.

## Interpreting a failure

| Observation | Check first |
| --- | --- |
| Preflight rejects frames | Confirm the console path, architecture and available ETW permissions. The test never elevates. |
| No ready cue | Verify that the hidden target can create a swap chain. Check `not_ready` in the manifest. |
| Too few windows | Look at raw frame intervals, the measurement bounds and any evidence of capture loss. A failed smoke check alone cannot diagnose a renderer. |
| No process evidence | Check the PID, process lifetime and sampler coverage before trying a wider window. |
| Session time instead of mock video time | Inspect `clock.csv`, the number of positive samples and any reported clock or segment problems. |
| Partial output | Keep the original folder. Verify recording and trace ownership before attempting recovery. Use a new directory for a repeat. |

## What still needs a separate trial

A software presenter exercises actual collection and conversion. It cannot validate a particular game's display path. The mock recorder cannot validate pixels, audio or real OBS settings. For a field test choose only relevant modules and follow the [runner guide](../skills/trace-aligned-testing/references/runner.md). Validate a known cue near both ends of a real recording, compare a sampler-only run, and check independent hardware evidence before assigning a cause or physical latency.
