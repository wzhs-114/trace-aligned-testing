# Running one test

Run commands from the installed skill directory, or resolve the script paths from that directory. All sources are optional. The examples show syntax for an already authorized run. Replace PID 1234, paths and scene names. The runner does not launch a game, install software or request elevation.

## Background capture

- Run the CLI through the host's background process facility. Capture stdout and stderr without opening a terminal, taking focus or sending hotkeys. Read `Ready: measurement started` from stderr and relay it through the existing conversation only if the operator needs a cue. Keep the process handle for cancellation and read the final JSON from stdout.
- Collect numeric signals directly. When video is authorized, use the existing OBS connection and align logs by time. Keep telemetry out of the picture unless the user explicitly requests it. A request for a live display and a request to include it in the recording are separate choices.
- Leave existing windows and overlays as found. If a source needs a visible UI, choose an equivalent background source or report the missing signal. Do not switch on a display to make a check pass.

## Select only what can answer the question

```sh
python scripts/capture.py --help
python scripts/capture.py doctor --collect process,frames --pid 1234
python scripts/capture.py record --collect process,frames --pid 1234 --duration 15 --out runs/map-01
python scripts/capture.py review runs/map-01
python scripts/capture.py review runs/map-01 --frame-ms 40 --before 0.5 --after 0.75 --json
```

`doctor` without a selection lists all capabilities. It does not join OBS, read gamepad reports or start a trace. It may check system APIs, registered utilities and the availability of monitoring data. When a capability is unavailable, decide whether the question can be answered without it. The runner refuses to silently drop a requested collector.

| Collector | When useful | Requirements and limits |
| --- | --- | --- |
| `process` | CPU, memory, process I/O, GPU 3D and video memory | Windows, one PID. `--no-gpu` skips PDH. [Metrics](windows-metrics.md) |
| `frames` | Per-frame application timing | Windows, one rendering PID, trusted PresentMon 2.x. [Frames](frames.md) |
| `hardware` | Temperatures, frequencies, power and device load | Windows. Prefer a running RTSS OverlayEditor panel, then Afterburner at preflight. Use [required metrics](windows-metrics.md#hardware-sensors) for the question. |
| `usb` | Arrival/removal and initial device presence | Windows notification API. `--usb-id` can narrow to a product. [Connections](controller.md) |
| `gamepad` | Button edges, sticks and triggers | One supported wired gamepad, optional `hidapi`, `--allow-gamepad`. [Input](controller.md) |
| `haptics` | DualSense feedback levels | Verified [HapticTrace engine](optional-tools.md), compatible playback endpoint, `--allow-haptics`. [Feedback](controller.md#live-feedback-via-haptictrace) |
| `audio` | Volume, mute and peak readings per session | One PID, optional Python packages, `--allow-audio`. [Game and web profiles](audio.md) |
| `usbtrace` | System-wide transfer event timing | Windows, already authorized elevated shell, `--allow-system-trace`. No VID:PID filtering. [USB ETW](usb-trace.md) |
| `wpr` | Short system-wide activity trace | Windows, already authorized elevated shell, `--allow-system-trace`. [System traces](system-traces.md) |
| `obs` | Visual/audio evidence | Local OBS already running, optional `websockets>=15` and `--allow-obs`. [OBS](obs.md) |

Choose one or more names separated by commas. For USB issues consider both device-specific input and transport. Start with connections and the appropriate input bridge. Add system-wide header tracing only when the question and authorization call for that scope. Never infer that a device filter applies to a system trace. For an unfamiliar device, consult its protocol or a trusted existing logger, identify a clock bridge and use [alignment](alignment.md). Never guess a report layout.

## What happens on one start

1. Check the selected interfaces. Create a **new** directory. Existing paths are rejected. A single monotonic origin is related to native QPC ticks and UTC. Capture files are local and private.
2. Start selected samplers together. If OBS was requested, wait until those samplers are ready before starting an idle recorder. Each phase has a timeout (`--startup-timeout`, default 20 seconds). Pre-roll is preserved.
3. Begin the test action at `Ready: measurement started` on stderr. `--duration` is the requested measurement time in seconds, separate from preparation and finalization. A trial can end early on failure. Keep the target alive until collection finishes.
4. Stop and flush the owned resources. Ctrl+C requests a partial result. If controller input fails **during** a USB watch, the remaining selected sources continue for the original observation period so removal and reconnection can still be seen. The run is partial. Reconnected input needs a fresh segment. Do not kill the console during cleanup. Keep the original documents on interruption. Never stop shared recorders or trace sessions by a guessed name.
5. Read `session.json` for the measurement bounds, selected sources, readiness times, sample counts, clock residuals and status. `complete` refers to lifecycle completion only. Inspect warnings and signal coverage. Any `.part` files are interrupted writes. Do not splice them into a new run.

## Review without repeating the run

`review.json` is the initial navigation report. `review RUN` regenerates a report on stdout using the stored selection by default. A new threshold changes only the displayed result. Use `--json` for exact logical CSV record numbers (header is 1), window boundaries, warnings and missing coverage.

- Windows are seeded by frame intervals ≥ `--frame-ms` (default 50), observed button presses, gamepad report gaps, connection changes and optionally CPU readings ≥ `--cpu-at-least`. Adjacent/overlapping windows merge. Default padding is one second on either side. These are review rules, never pass/fail thresholds.
- Native gamepad runs use the raw input to verify the press list. A missing or inconsistent list is reconstructed and flagged. A `report_gap` marks the first report after a discontinuity. Increase `--before` to cover the entire gap if needed. A gap alone cannot demonstrate a physical disconnect.
- Feedback activity, audio threshold crossings, mixer changes and meter gaps also flag review windows. No signal and no evidence have distinct results. `audio DIR` can replay the original Web Audio QA tables. `controller DIR` can pair input with HapticTrace blocks. Both offline commands work without the optional providers.
- `process`, `hardware` and raw input provide context. A process-only run can have useful measurements and no candidate windows. Inspect `process.csv`, or set a deliberate CPU threshold. Review a normal interval separately.
- Windows use the formal measurement interval. Filtered records and original timestamps remain in the input files. Samples averaged across the boundary cannot be assigned to a shorter interval. A recording may end earlier than expected. Check extrapolation and final file coverage.
- `estimated_video` is an estimated seek position. `session` means seconds after the monotonic sampler origin, not media time. Check the clock warnings before claiming anything finer. Unreliable frame links appear separately in `unlinked_frames`. WPR evidence stays in the ETL for manual correlation.
- `doctor` exits 0 for an inventory and 1 for unavailable explicitly selected sources. `record` exits 0 on a complete run with review, 1 on partial collection or review failure, 2 on invalid input or failed preflight. Never treat exit 0 as a passing test.

## Extend without increasing routine cost

Keep an existing specialized logger when it already produces evidence. For an offline source, provide ordered CSV with a documented timestamp unit, event semantics and clock origin. Use `align.py` only after measuring its relationship to the recording clock.

For a reusable live source add a small module under `scripts/collectors/`. Register its name and any authorization gate in `core/session.py`. Its `doctor(options)` reports availability without starting a session. `run(ctx)` creates outputs exclusively in `ctx.root`, records `ctx.elapsed_us()` or a measured conversion, calls `ctx.ready()` once, watches `ctx.stop`, closes its own handles in a finalizer and returns a JSON-safe summary with `files` and `samples`. Use `ctx.warn` for static warning codes. Do not emit secret values or external paths in summaries. Add per-source validation and clock-boundary tests before integrating its rows into `core/review.py`. Keep optional imports inside the selected adapter.
