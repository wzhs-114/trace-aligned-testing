# Windows frame intervals

Use the `frames` collector when a visual hitch, rendering regression or input-to-display question calls for frame-level evidence. Pair it with `process` for context. For recording overhead, compare the same route and settings with the sampler alone and with OBS. A sparse CPU or GPU sample cannot explain an individual slow frame by itself.

## Prepare

1. Select one verified rendering PID. Launchers and child renderers can have different PIDs. Keep it active and presenting through the test. Do not use an all-process capture to find it.
2. Supply the trusted [PresentMon console](https://github.com/GameTechDev/PresentMon/blob/main/README-ConsoleApplication.md) executable with `--presentmon` if the doctor does not find a supported version. Automatic discovery checks the registered RTSS installation for exact official x64 binaries from [2.3.1](https://github.com/GameTechDev/PresentMon/releases/tag/v2.3.1) and [2.6.0](https://github.com/GameTechDev/PresentMon/releases/tag/v2.6.0). Explicit selection trusts your file. A positive probe checks availability only. The live run validates required command-line options.
   Check [hardware](windows-metrics.md#hardware-sensors) separately for temperature, clocks and power. The console can be present even when the RTSS panel is inactive.
3. Start measuring after the ready signal. ETW events can be buffered for several seconds. If the first complete record never arrives, verify the PID, rendering activity, ETW permissions and game policy. The collector never requests elevation. A missing process name can be normal for a PID-scoped trace. If `frame_pid_exit_detection_limited` appears, verify the original PID remained alive throughout the run. The console may not detect the exit of a process whose identity Windows hides.
4. Stop via the coordinator. It closes only its unique named session. A finite timed capture is a fallback. The original `frames.raw.csv` stays local even after failure and can contain application names and addresses. It may be UTF-16 with a BOM. The derived `frames.csv` is UTF-8.

## Review

- `t_us` is the session offset of a clock event. Conversion subtracts `qpc0` from each integer tick **before** scaling by the measured `qpc_hz`. Reuse the exact anchor from that run. Never assume a fixed frequency or treat raw QPC ticks as nanoseconds. See [Windows counter timing](https://learn.microsoft.com/en-us/windows/win32/sysinfo/acquiring-high-resolution-time-stamps).
- The default `present` clock uses `TimeInQPC` and `MsBetweenPresents`. A spike describes the interval **ending** at that Present call. Look back by at least that interval. It is neither GPU time nor proof that a frame reached the display. A compatible older tick field is `QPCTime`.
- An imported `CPUStartQPC` plus `FrameTime` pair uses the separate `cpu_start` clock. Avoid pooling the two definitions. A CPU start alone cannot timestamp a Present call.
- `frame_ms` is the selected interval. Blank means absent or nonpositive. `gpu_busy_ms`, `gpu_ms` and `cpu_busy_ms` retain measured zeros. `display_ms` is interpreted using the report's `display_metric` (time between display changes or displayed duration). Missing display metrics are not counted as proof of a drop.
- `pid`, `swap_chain`, `raw_record` and `qpc` preserve provenance. Multiple swap chains trigger a warning. Separate them before comparing percentiles or diagnosing hitches. Validate the intended renderer with the recording. Check for device resets, capture losses, independent controls and missing measurements within the actual measurement window.
- Feed `frames.csv` to [the offline review helper](alignment.md) with `--time-col t_us --unit us --metric frame_ms --at-least 50` to find candidate moments. Use the threshold appropriate to the test, and treat a lack of matches as distinct from a lack of samples.
