---
name: trace-aligned-testing
description: Plan, capture or review real-device tests using OBS, frame times, process counters, sensors, USB/gamepad events, DualSense haptics, Windows audio session meters or system traces. Use for 实机联录、录像对时、卡顿、USB 掉线、手柄触觉、音频排查与网页声音. Skip code-only debugging and routine unit tests.
license: MIT
---

# Trace-Aligned Testing · 录像与日志对齐测试

State the decision first. Use the user's language. Inspect available evidence before asking for a rerun. A plan-only request ends with a short plan.

## Choose the minimum evidence

Select signals that could change the conclusion. Read only the relevant guides. The combinations below are starting points, not fixed bundles.

| Question | Start here |
| --- | --- |
| Already have a capture folder? | `python scripts/capture.py review RUN`. For separate logs use [alignment](references/alignment.md). |
| How should someone reproduce this? | [Capture plan and controls](references/capture.md). Give the operator a ready cue, a short action and a stop condition. |
| Game hitch or regression? | [Frame intervals](references/frames.md) plus [target process](references/windows-metrics.md). |
| Heat, power or clock changes? | [Hardware sensors](references/windows-metrics.md#hardware-sensors). Require the relevant metric. Prefer RTSS, then a running Afterburner. |
| USB or wired controller issue? | Consider [input and haptic levels](references/controller.md) and [connections and transfers](references/usb-trace.md). Distinguish report gaps from disconnections. Choose signals by device protocol and symptom. |
| A muted app, web sound or suspect playback? | [Audio meters and offline exports](references/audio.md). Separate session activity, mixer state, captured sound and human hearing. |
| Missing optional adapter? | [Check compatible sources and paths](references/optional-tools.md). Never install dependencies silently. |
| Wait, file access or driver activity? | [WPR or selected ProcMon records](references/system-traces.md). |
| Need to see or hear the event? | Add [OBS](references/obs.md) only when authorized. Check recording overhead against a sampler-only control. |

## Run or review

- Keep collection in the background. Use CLI output, logs or read-only APIs. Only show a console, overlay or preview on explicit request. Preserve focus and the user's existing display settings. See [background capture](references/runner.md#background-capture).
- Resolve scripts from this skill directory. Python 3.10+. For live work read [the runner](references/runner.md). Check only selected sources with `python scripts/capture.py doctor --collect process,frames`. Availability does not prove a live measurement.
- Choose one comparison and one prediction. Confirm recording scope, device, PID, output and host permissions. Do not elevate, change device settings or disturb an existing recording. A system-wide trace requires separate scope. Keep source files private.
- Use one monotonic origin per continuous segment. Verify a short pilot before a longer run. Preserve partial evidence. After a boundary, re-anchor before combining timelines. Missing data stays unknown.
- Give the finding, the shortest useful interval, file and record numbers, one comparable normal interval and any gap that changes the conclusion. Separate logs, inspected media, operator impressions and hypotheses. No media means no visual claim. Temporal overlap alone establishes neither cause nor physical latency.
