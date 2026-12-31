# Wired controller evidence

## Start with one existing segment

From the skill directory, pass a run containing `input.csv`, or the HapticTrace segment containing `signals/input.csv` and `sync.json`. Pick a single segment, even if the operator performed one continuous action across several files.

```sh
python scripts/capture.py controller segment --window-ms 200 --sample-rate 48000
```

Replay opens only structured files. It requires neither a device nor a HID library. Compare the returned `input_record` and `t_us` with the raw input CSV. The header is record 1. The initial state is a baseline. The same rule applies after a skipped or repeated sequence byte and after a host read gap greater than 32 ms. The latter is a conservative review policy for these supported wired controllers, including a jump of an entire 256-count cycle. It can suppress an uncertain press. `time_gaps` and `sequence_gaps` describe observations and cannot count actual lost packets.

- `presses` includes all reconstructed button edges. `video_candidates` excludes events outside known video bounds. A missing or unusable clock leaves this count unknown. `position` distinguishes bracketed, extrapolated and outside events. Check both ends against playback for fine comparisons.
- A partial session, failed OBS sidecar or unusable clock leaves input in sampler time only. A single positive anchor, a slow probe, excessive offset spread or an anchor count mismatch also removes the video link. The offline tool cannot verify the provenance of a standalone CSV. A known session or segment break requires another set of anchors.
- For each discontinuity, `report_gaps` links the last host read (`interval_start_us`) to the next observed report (`t_us` and `input_record`). Inspect the original rows on either side. A changed button after a gap establishes a new baseline. Check USB arrival and removal observations independently. A controller that never resumes cannot produce an ending report, so check `failed_us` and watcher coverage too.
- If the matching `haptics_blocks.csv` exists, use the recorded sample rate. Each search window starts at the host input timestamp. `nearby_haptics` reports absolute peaks from valid blocks **fully inside** that window. It stays null if none qualify. A block straddling either boundary can peak outside the window.
- `haptic_coverage` describes measured block intervals intersecting the window. `observed_us` counts overlapping time once, including clipped edge coverage. `largest_gap_us` is the longest unobserved span. Blocks with missing data, a timestamp error or contradictory silence are excluded. Device-position jumps, discontinuity flags and timing mismatches larger than the smaller of 1 ms or one tenth of a block flag possible gaps. Timing jitter below this threshold remains visible in the coverage values.

Reported input time is when the host read a report. A nearby output peak can belong to an earlier action. Neither validates the actuator's physical motion, response latency, causality or the operator's experience.

## Choosing live sources

| Question | Select | Scope |
| --- | --- | --- |
| Did this model disconnect? | `usb` with `--usb-id` | Windows USB interface snapshots, arrivals and removals |
| What button state was reported? | `gamepad` with `--allow-gamepad` | One wired DualSense or DualSense Edge gamepad interface |
| Were input gaps near an interface change? | `usb,gamepad` | Two observations on one sampler clock |

Only live gamepad input needs the optional `hidapi` distribution, imported as `hid`, with HID bus type metadata. The implementation restricts reads to Sony's wired gamepad usage, 64-byte report ID 1. It does not collect generic HID devices, Bluetooth reports, keyboard text, bus payloads, microphone audio or actuator output. No output report is sent. The haptic comparison above needs an existing measured signal file.

```sh
python scripts/capture.py doctor --collect usb,gamepad --usb-id 054c:0ce6
python scripts/capture.py record --collect usb,gamepad --usb-id 054c:0ce6 --allow-gamepad --duration 15 --out runs/controller
```

Use `054c:0ce6` for DualSense and `054c:0df2` for DualSense Edge. Run the second command only with approval to read gamepad input. A combined run automatically narrows connection notifications to the selected controller model. Matching by vendor and product cannot distinguish two units of the same model. Pick one connected controller.

If the gamepad reader fails after the ready signal, a paired USB watcher and the other selected sources stay active until the original stop time. Check `failed_us` and `gamepad_stopped_watch_continues` in the partial manifest. No further input is read after the disconnect. Start a new segment for reconnected input. Initial setup still requires a readable device. For a device absent at the start, use `usb` alone.

The USB log contains run-local aliases. Model IDs are omitted unless a selector is in use. Serial numbers and raw interface links stay out of the CSV. `initial` means observed during inventory. An arrival or removal during enumeration supersedes snapshot membership for that interface. `usb_target_not_observed` means the target was never seen. Notification times are host observations, not electrical transition times. Keep system-wide USB tracing disabled when only controller-specific evidence is authorized.
