# Trace-Aligned Testing

[简体中文](README.zh-CN.md) · [Skill](skills/trace-aligned-testing/SKILL.md) · [Capture guide](skills/trace-aligned-testing/references/capture.md) · [Log formats](skills/trace-aligned-testing/references/alignment.md)

**Reproduce a problem in game while your agent records the run and lines up the logs with the video.**

You close the map ten times and the game stutters once. Which attempt was it, and what was the game process doing at the time? Here’s how to set up that test in Codex.

> Use $trace-aligned-testing to record the game with OBS and log frame times and resource usage for the game process. Let me know when you're ready. I'll open and close the map a few times.

The agent checks which tools are available, confirms what to record, then starts recording and sampling in one run. When you get the cue, play as usual. You can keep the game in focus and the numbers off the screen. Afterward, the agent points you to short stretches of video and the matching log rows so you can compare a hitch with a smooth map close.

For a missed button press, compare controller input, USB disconnects and haptic signals. If a web page still plays sound after you mute the game, check the two audio sessions separately. For a temperature check, log GPU temperature alone.

Live capture primarily targets Windows. Video is optional, and you can review existing logs offline.

## Install the skill

In Codex, ask the built-in installer to fetch the skill directory.

```text
$skill-installer install https://github.com/wzhs-114/trace-aligned-testing/tree/main/skills/trace-aligned-testing
```

For a manual install, copy [`skills/trace-aligned-testing`](skills/trace-aligned-testing) into `$CODEX_HOME/skills/` (typically `~/.codex/skills/`). Check for an existing copy before replacing anything. Restart Codex if the skill list has not refreshed. Other Agent Skills hosts can use the same self-contained directory. The example inputs and tests stay in the repository.

### Other ways to use the skill

> Use $trace-aligned-testing to review this recording and frame-time log. Which seconds should I replay? What evidence is missing?

> Use $trace-aligned-testing to plan a comparison that checks whether recording affects frame pacing. Give me the plan only.

> Use $trace-aligned-testing to add a single start/stop action to my controller logger and OBS. Keep partial results if the recorder disconnects.

## Select only the sources you need

**Capture in the background by default.** The agent uses CLI output, logs or read-only interfaces and preserves game focus and existing display settings. Open a monitor window or overlay only on explicit request. For authorized recordings, use the background OBS connection and align the data by time. No on-screen telemetry is required.

```sh
python skills/trace-aligned-testing/scripts/capture.py doctor
python skills/trace-aligned-testing/scripts/capture.py record --help
```

`doctor` checks local capabilities without starting a recording. `record` loads only the named collectors. You can sample one process or coordinate multiple sources. Recording, controller input, feedback levels, session meters and system-wide traces require explicit permission. No dependencies are installed automatically.

| Question | Sources | Requirements and scope |
| --- | --- | --- |
| Slow game frames or a recording hitch? | [frames](skills/trace-aligned-testing/references/frames.md) + [process](skills/trace-aligned-testing/references/windows-metrics.md) | PresentMon 2.x for one rendering PID. CPU, memory, I/O and available GPU counters for the same process. |
| Heat, clocks or power over time? | [hardware](skills/trace-aligned-testing/references/windows-metrics.md#hardware-sensors) | Read the current RTSS panel first. Check a running MSI Afterburner if preflight cannot find the requested readings. Sensor cadence can be much slower than frames. |
| Missed button, disconnect or haptic issue? | [gamepad + usb + haptics](skills/trace-aligned-testing/references/controller.md) | Wired DualSense / Edge input with `hidapi`. USB notices are independent. Optional HapticTrace integration reads left and right feedback levels. |
| Which audio session carried signal? | [audio](skills/trace-aligned-testing/references/audio.md) | Inspect peak, volume and mute per target session. Optional game profiles distinguish the main process and its web audio service. |
| USB transfers, thread waits or file operations? | [usbtrace](skills/trace-aligned-testing/references/usb-trace.md) · [wpr / ProcMon](skills/trace-aligned-testing/references/system-traces.md) | Both ETW modes are system-wide. The ProcMon adapter takes a filtered CSV export. |
| What was visible or audible? | [obs](skills/trace-aligned-testing/references/obs.md) | A running local OBS with obs-websocket 5.5+ and optional `websockets>=15`. Existing recordings are left alone. |

Live capture primarily targets Windows. Read the [runner guide](skills/trace-aligned-testing/references/runner.md) before recording. Wait for `Ready`. Keep the raw signals and `session.json`. The first pass writes `review.json` and later reviews can use different thresholds. Keep run folders, real media and raw ETL files private.

### Can RTSS alone log GPU temperature?

Yes, when the running OverlayEditor plugin publishes a recognized temperature reading to shared memory. The in-game overlay can stay hidden while that feed is active. Check actual readings first. Capture uses a single source for the entire segment.

```sh
python skills/trace-aligned-testing/scripts/capture.py doctor --collect hardware --hardware-require gpu_temp_c
python skills/trace-aligned-testing/scripts/capture.py record --collect hardware --hardware-require gpu_temp_c --duration 15 --out runs/thermal-01
```

Check `source`, `metrics` and any `fallback` reason. Add `--hardware-source rtss` to both commands to insist on RTSS. The bundled PresentMon console has its own availability check. The skill ships no monitors, drivers or layouts and never launches or configures them. See the [setup checks and upstream downloads](skills/trace-aligned-testing/references/windows-metrics.md#hardware-sensors).

### Optional integrations

Offline reviews work without external projects. For live feedback select an extracted [HapticTrace v0.2.0](https://github.com/wzhs-114/HapticTrace/releases/tag/v0.2.0) directory. Live audio metering uses `pycaw`, `comtypes` and `psutil`. Only the optional game profiles need the [verified Web Audio QA checkout](https://github.com/wzhs-114/arknights-web-audio-qa/tree/1ecc066362d4e21fbb70734663c9e14e0c95819f).

```powershell
python skills/trace-aligned-testing/scripts/capture.py doctor --collect haptics --haptictrace "C:\Tools\HapticTrace"
python skills/trace-aligned-testing/scripts/capture.py doctor --collect audio --audio-profile endfield --audio-qa "C:\Tools\arknights-web-audio-qa"
```

Replace the example paths and use the same prepared interpreter to check and record. Supply paths per invocation or use [`link`](skills/trace-aligned-testing/references/optional-tools.md) to remember verified roots locally. The adapters check the selected sources, skip external workbench interfaces and leave mixer settings alone.

## Offline example · Match slow frames to video time

![Three synthetic slow frames at 8.40, 8.62 and 18.25 seconds result in two review windows totaling 4.22 seconds.](docs/review-windows.svg)

Run this from the repository root with Python 3.10 or later. The example uses only the standard library and synthetic data. You can try it without OBS, an account or a video file.

```sh
python skills/trace-aligned-testing/scripts/align.py examples/hitch/clock.json examples/hitch/frames.csv --metric frame_ms --at-least 50 --label-col phase
```

A frame sampler started 2 seconds before the video. Three rows meet the example's 50 ms threshold. The helper adds one second of context on both sides, then merges overlapping intervals.

| Seek in the video | CSV records | What to inspect |
| --- | --- | --- |
| 7.400–9.620 s | 4 and 5 | Two slow frames while panning, 220 ms apart |
| 17.250–19.250 s | 7 | A slow frame while closing the map |

That is **4.22 seconds to inspect** in a 30-second example. The result is a list of candidate moments. It takes actual playback to say what was visible and a control run to investigate why. [Inspect the inputs](examples/hitch) or add `--json` to inspect every event, warning and source record.

## Review several signals at once

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/joined
```

[This synthetic run](examples/joined) has pre-roll, ten measured seconds and a tail. It produces **two windows totaling 1.660 seconds**. In the second window, USB removal was observed at estimated video time 7.340 s, a 75 ms frame interval ended at 7.400 s and the device reappeared at 7.700 s. Add `--json` for precise locators, including records 8–10 of `process.csv`.

This gives you somewhere to look. To test whether the disconnect caused the hitch, run a control. The example contains synthetic timing records only, so the unverified video and unknown duration warnings are expected.

### Did a missed input coincide with a USB disconnect?

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/controller
python skills/trace-aligned-testing/scripts/capture.py controller examples/controller --window-ms 24
```

In this [synthetic controller run](examples/controller), two host reads are **40 ms apart**. Circle is already down when reports resume. The two other presses have clear edges. The USB watcher saw no removal. The second command also checks nearby haptic blocks and their coverage. Without a recording clock, the report keeps sampler timestamps.

### Compare a button, controller feedback and audio activity

```sh
python skills/trace-aligned-testing/scripts/capture.py review examples/feedback
python skills/trace-aligned-testing/scripts/capture.py audio examples/audio-qa --video-range 0.05 0.10
```

- In the [combined example](examples/feedback), review **0.115–0.185 s**. The host reads a button at 0.140 s. A feedback block and a web session meter both show activity at 0.150 s. This is a lead for a control, with no claim about actuator motion or audibility.
- In the [Web Audio QA export](examples/audio-qa), the start is inclusive and the end exclusive. The muted main session exceeds the threshold in one of two readings. The web service exceeds it in both. Omit the range to see a missing observation. Add `--json` for per-session counts and record locators.

## Use your own data

The included [command-line tool](skills/trace-aligned-testing/scripts/align.py) is offline. It reads a clock and a CSV, prints a report and leaves the originals alone. No OBS credentials, network calls, capture driver or automatic device control are involved in running it.

If your project already queries OBS, the optional [AnchorLog](skills/trace-aligned-testing/scripts/anchors.py) adapter can write a clock CSV as the capture runs. The host keeps control over connection, recording and segment changes. See the [integration example](skills/trace-aligned-testing/references/capture.md#optional-python-adapter).

Each recording segment needs time anchors and a log on the same monotonic clock. Use an existing `sync.json`, `recording.json` or normalized clock CSV. The following example shows microsecond input events, including events outside the clip.

```sh
python skills/trace-aligned-testing/scripts/align.py examples/input/clock.csv examples/input/presses.csv --time-col pad_us --unit us --label-col button --duration-s 6
```

- [Plan a capture](skills/trace-aligned-testing/references/capture.md) with an operator, a short pilot, an overhead control and safe cleanup.
- [Map the clocks](skills/trace-aligned-testing/references/alignment.md) with the median offset of advancing OBS probes. Use a fresh segment after pauses or resets. Keep unrelated clocks separate.
- [Review the evidence](docs/review.md) with a positive case, a missing-clock case and a control. A missing sample is unknown. A driver event does not measure end-to-end physical latency.

## Provenance and checks

This workflow grew out of [HapticTrace](https://github.com/wzhs-114/HapticTrace) and [a game audio QA investigation](https://github.com/wzhs-114/arknights-web-audio-qa). The public fixtures are synthetic. [Design notes](docs/review.md#design-influences) explain the testing practices behind the skill.

```sh
python -B -m unittest discover -s tests -v
```

To exercise the real Windows collection path, follow the [validation guide](docs/windows-validation.md) and run `python -I -B tests/windows_smoke.py --out runs/warp-01`. A hidden software presenter injects slow frames. The test collects real PresentMon and process data and checks that offline replay matches the initial report. The optional mock OBS and USB watcher are independent. No game or desktop recording is needed.

[MIT license](LICENSE). For a bug report, include a minimal synthetic clock and a few event rows. Keep real footage, private window titles and credentials local.
