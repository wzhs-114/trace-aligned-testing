# Plan a run a person can actually finish

Use only the parts that change the next decision. A developer may already have an adequate recording, event log, test fixture or automation hook.

## 1. Decide what one run should distinguish

- Write the claim as an observation. “Opening the map stalls the game for at least 50 ms” needs the frame series, the map action and a control. “The recorder caused the stall” needs a different comparison.
- Look for an existing matching run first. Check build, device, scene, settings and the source of each timestamp. Preserve first failures, including incomplete captures. Use copies for conversion.
- Prefer an existing test runner, device logger or capture bridge. If a deterministic test answers the whole question, use it. If a manual trial is needed, ask the operator only for actions the agent cannot observe or perform with permission.
- Write down the one variable to change, a comparable baseline and the smallest difference worth acting on. Establish what a normal result looks like. Do not choose a pass threshold after seeing the output.
- Separate preparation, authorized execution and review. Respect local rules for focus, input, recording and storage. A request for a plan ends with a plan.

## 2. Prepare once

| Signal | Capture it at | Check before the long run |
| --- | --- | --- |
| Operator action | Input edge or explicit marker on the sampler clock | A deliberate press produces one identifiable event |
| Visual result | The intended window or device feed | A short recording shows the intended scene, with no private overlays |
| Metric | The source closest to the claim | Known units, clock, sampling cadence, sequence numbers and dropped samples |
| Sound or haptics | Identified stream, channel or sensor | A known action changes that channel and a quiet interval is plausible |

Save one manifest per segment with a run ID, build, settings, device, baseline, stream names, units, clock origins and known gaps. Keep secrets, device identifiers and absolute paths out of shared reports. Restrict recording to the needed sources. Microphone, notifications and incidental conversations rarely belong in a performance test.

### Reuse an existing OBS bridge

A single authorized start action can coordinate several tools. Simultaneous launch alone does not synchronize their clocks. Adapt this sequence to the host's existing interfaces.

1. Check disk budget, intended scene, track routing, output directory and recorder status. If a recording already exists, leave it alone. Use an explicitly agreed read-only observation path or wait.
2. Create a fresh run directory. Record a monotonic origin, start the sampler, verify it writes valid rows and capture a short baseline. Keep secrets in the host's credential mechanism.
3. Request recording through the existing integration. Mark ownership only after success and an unambiguous transition to the intended output. Preserve enough state to handle partial startup.
4. Poll [GetRecordStatus](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md#getrecordstatus). Bracket each call on the **same** monotonic clock as the sampler. Store `mid_us`, `obs_ms` and `rtt_us` as shown in [Alignment](alignment.md). Confirm the output is active and advancing. Keep a few anchors near both ends and some throughout. Never poll on the sampling hot path.
5. Follow the [background capture](runner.md#background-capture) rules. Let the operator act naturally. Prefer an existing game event near each end of the recording as a cross-check. Avoid adding a test overlay or requiring a window switch.
6. Detect pause, resume, reconnect, output change, file rotation or clock reset. Seal the current segment, identify its actual file and obtain fresh anchors for the next segment. Do not stitch across a gap using a single offset. If a segment boundary is uncertain, flag it and keep separate evidence.
7. On success, cancellation or error, capture the last safe sample. Stop only resources **this run started and still owns**. If ownership changed or is in doubt, leave the recorder alone and surface the issue. Flush logs, await finalization, and retain partial results and failure context.
8. Verify the real output file, duration, expected tracks, readable frames and expected audio content. Check sampler start/end coverage, gaps and the independent cues. A file being present or an audio track being declared cannot certify the content. Skip further trials if the pilot failed.

Without a bridge, use a normal action captured in both sources, such as opening the map and its input event. Repeat near the end and record the uncertainty. Without a shared cue or clock link, report each timeline separately. Never infer an offset from file modification time.

### Optional Python adapter

If the project already has a status callback but lacks clock logging, use [AnchorLog](../scripts/anchors.py). Both the event sampler and the adapter must use the **same** origin and monotonic function. Here the host supplies a bounded status request, segment identity checks and the polling schedule.

```python
from anchors import AnchorLog  # import from the installed skill's scripts directory

# The host has already started the sampler and confirmed the intended recording.
with (segment / "clock.csv").open("x", newline="", encoding="utf-8") as output:
    probes = AnchorLog(output, sampler_origin_ns)
    for _ in host.probe_ticks():
        if host.segment_changed():
            probes.seal()
            break
        probes.poll(lambda: obs.call("GetRecordStatus"))
```

Run this on the existing control loop. Give the OBS client a finite timeout. Use a single writer and call `seal()` on an output change, including events delivered inside the status callback. On any exception, the surviving rows remain available and this instance refuses more samples. Handle recorder and sampler cleanup in the host's own finalizer. The adapter performs no connection setup and never sends start/stop commands. The host must detect seamless file splits even when elapsed time keeps increasing.

## 3. Keep the handoff small

Send just the human steps. Example for two comparable trials with capture already prepared and approved.

> **Ready when the indicator turns green.** From the same save, stand still for three seconds. Open the map, pan once left and close it. Wait three seconds. Repeat once with the overlay off. Stop if the feed goes black or the test affects normal play. Tell me which pass felt different, if either.

If the control needs a different build, provide a reversible switch and verify it before the next run. Avoid asking the operator to transcribe times the instruments can supply.

## 4. Match evidence to the claim

### Frame pacing and capture overhead

Keep scene, route, frame cap, cache state and quality settings comparable. Include a warm-up. For a suspected recorder effect, log the same frame metric with the sampler alone and again with the sampler plus recording. Check recording drops separately. A hitch in the video may be in the encoder. Use a map-open marker and compare the same interval in each pass. Count distinct hitches separately from the number of slow frames.

### Input, haptics and audio

Keep a physical action, driver report, application event, rendered frame and perceived effect distinct. For example, align button edges with a haptic stream, inspect a normal press and a suspect press, and ask whether the operator felt the difference. A command on an output stream does not measure motion at the hand. Missing blocks are unknown. An audio track can be silent even when track metadata is valid.

### Desktop UI and intermittent failures

Sample refresh requests or state changes alongside the recording. Inspect the transition, including the frame immediately before success. A final screenshot can hide temporary blanking. For rare failures, keep the original incident and compare a matched normal interval. A clean rerun describes only that rerun.

## 5. Return a decision

Give the main finding first. For each important claim, include the run and segment, a seek range, the log record or source locator, what changed, what stayed the same, and the limit of the evidence. Distinguish measured values, observed media, operator impressions and hypotheses. Identify one low-cost check only when it can change the decision. Link private artifacts locally. Share sanitized derivatives only with permission.
