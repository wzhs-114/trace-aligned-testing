---
name: trace-aligned-testing
description: Plan, capture or review real-device tests using OBS recordings, frame times, process counters, hardware sensors, USB/gamepad events, haptics or Windows traces. Use for 实机测试、联录、卡顿、USB 掉线、手柄输入与录像对时. Skip code-only debugging and routine unit tests.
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
| Game hitch or regression? | [Frame intervals](references/frames.md) plus [target process](references/windows-metrics.md). Add sensor data for a thermal or power hypothesis. |
| USB or wired controller issue? | Consider both [input and existing haptics](references/controller.md) and [connections and transfers](references/usb-trace.md). Watch unplug/reconnect separately from report gaps. Choose other signals from the actual device protocol and symptom. |
| Wait, file access or driver activity? | [WPR or selected ProcMon records](references/system-traces.md). |
| Need to see or hear the event? | Add [OBS](references/obs.md) only when authorized. Check recording overhead against a sampler-only control. |

## Run or review

- Resolve scripts from this skill directory. Python 3.10+. For live work read [the runner](references/runner.md). Check only selected sources with `python scripts/capture.py doctor --collect process,frames`. Availability does not prove a live measurement.
- Choose one comparison and one prediction. Confirm recording scope, device, PID, output and host permissions. Do not elevate, change device settings or disturb an existing recording. A system-wide trace requires separate scope. Keep source files private.
- Use one monotonic origin per continuous segment. Verify a short pilot before a longer run. Preserve partial evidence. After a boundary, re-anchor before combining timelines. Missing data stays unknown.
- Give the finding, the shortest useful interval, file and record numbers, one comparable normal interval and any gap that changes the conclusion. Separate logs, inspected media, operator impressions and hypotheses. No media means no visual claim. Temporal overlap alone establishes neither cause nor physical latency.
