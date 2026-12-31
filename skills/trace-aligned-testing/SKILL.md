---
name: trace-aligned-testing
description: Plan or review real-device tests by aligning OBS footage with performance samples, input, audio, haptics or application logs. Use for 实机测试、联录、录像与日志对时、定位卡顿、回放复核 when live behavior or the operator's experience matters. Skip routine unit tests and code-only debugging.
license: MIT
---

# Trace-Aligned Testing · 录像与日志对齐测试

Start with the decision the evidence must support. Work in the user's language. Leave the operator as little manual work as possible.

## Route the request

- **Existing evidence** → inventory the recording, run/segment IDs, logs, clocks and prior observations. Go straight to review when they answer the question. Preserve the original failure even if a rerun is clean.
- **Plan or build a capture workflow** → read [Capture](references/capture.md). Prefer existing bridges. Connect one start/stop action to sampling, recorder status probes, finalization and a review index. If the user asked for a plan, return a short run card and stop.
- **Authorized live trial** → run the smallest discriminating control below. Confirm the permitted device, window, inputs and scope before taking control. Respect any stricter host rules. Avoid changing unrelated state or stopping someone else's recording.
- **Cause still unclear** → hand off the observation, counterexample and smallest failing interval to a debugging workflow. Keep the evidence usable without this skill.

## Run only what changes the answer

1. State one prediction, the comparison, the observable signal and what would change the decision. Hold build, scene, settings and test route steady except for the variable under test.
2. Check the intended sources in a short pilot. Verify readable footage, expected tracks, advancing samples and a common time reference. For performance questions, consider the cost of recording itself. Preserve a sampler-only control where it matters.
3. Give the human a ready signal, a short action, a stop condition and at most one subjective question. Capture routine timing automatically. Keep natural playback and instrumented interventions separate.
4. Record the sampler's monotonic origin. Bracket OBS elapsed-time probes through the run. Start a fresh segment on pause, split, reconnect or reset. On failure retain partial evidence, clean up only owned resources and restore changed settings.

## Review and report

1. Check clocks, coverage, missing samples and independent cues before translating timestamps. Read [Alignment](references/alignment.md) for the input contract, warnings and examples. From this skill's folder, run `python scripts/align.py --help`. The helper runs offline and requires Python 3.10+.
2. Inspect the suspect interval in the media and a matched normal interval. Cite segment, seek range and source records. If you cannot view the recording, label results as log-derived candidates. If clocks cannot be linked, keep timelines separate.
3. Lead with the decision and evidence. Separate measurements, visible or audible behavior, human feedback and conjecture. A missing sample is unknown. A software timestamp alone cannot establish physical latency or causation.
4. Name the remaining gap and one useful next comparison, if needed. Do not demand another run to confirm what is already visible. Keep private captures local and sanitize reports before sharing.
