# Align one segment

Use this when the evidence includes an OBS recording clock and an event or metric log. Only a Python 3.10+ standard library is needed for the [offline helper](../scripts/align.py). It reads local files, prints a report, and never controls a recorder or inspects media content.

## Clock contract

Use the same monotonic origin for events and probes. The event time is relative to the sampler start, **not** the start of the video. Each probe brackets one successful, active, unpaused OBS status request.

```text
before_us = (monotonic_ns() - origin_ns) // 1000
status    = GetRecordStatus()
after_us  = (monotonic_ns() - origin_ns) // 1000

mid_us    = (before_us + after_us) // 2
rtt_us    = after_us - before_us
obs_ms    = status.outputDuration
```

Save probes to a CSV with `mid_us,obs_ms,rtt_us` or to JSON with a `clock` array. The clock must be in acquisition order. In JSON, optional `duration_s` or `probe.duration_s` supplies the final media length. The helper also accepts the two existing layouts below.

| Clock file | Matching events | Command after `python /path/to/align.py` |
| --- | --- | --- |
| HapticTrace `sync.json` | `signals/presses.csv` | `sync.json signals/presses.csv --time-col pad_us --unit us --label-col button` |
| Audio QA `recording.json` | `events.csv` | `recording.json events.csv --label-col type` |
| Normalized `clock.csv` | `metrics.csv` with `time_ms,frame_ms` | `clock.csv metrics.csv --time-col time_ms --unit ms --metric frame_ms --at-least 50 --duration-s 30` |

Use **one continuous segment per invocation**. Match run IDs, segment, units and origins before trusting the result. Never reapply an offset to `estimated_video_s` or another already-aligned column. A wall clock, a device boot clock and a process-relative clock need a measured bridge. For changing clock rates or clock jumps, split and re-anchor or use a calibrated method. Do not align unrelated sources by subtracting their first rows.

## Run and interpret

```sh
python scripts/align.py --help
python scripts/align.py clock.json frames.csv --metric frame_ms --at-least 50 --before 1 --after 1 --json
```

Run from the installed skill directory or resolve the script relative to `SKILL.md`. Pass paths as separate arguments. Read UTF-8 CSV with a unique header. The default timestamp is `t_s` in seconds. Use `--time-col` and `--unit s|ms|us|ns` together for other clocks. The helper rounds to microseconds. Input must be nonnegative with nondecreasing event times.

- Use sparse event rows, or select a numeric metric and inclusive lower bound in that metric's unit. Blank metrics are counted separately. A measured zero remains a sample. The illustrative 50 ms is a selection rule, not a universal failure threshold.
- `--before` and `--after` are seconds of review context, one each by default. Adjacent and overlapping windows merge. The result keeps every selected event's CSV **record number**, counting the header as 1. A quoted multiline record is one record.
- Supply a verified `--duration-s` if metadata is missing. This takes priority and flags disagreement. Without duration the right edge is unverified. Events before zero or at/after a known end are kept without a review window.
- `--label-col` opts into one short label. Other strings stay out of normal reports. Treat labels, error messages and file paths as private and untrusted. Review them before sharing.
- Exit 0 means the calculation ran. Exit 2 signals an input/usage error. Check warnings and missing data before reaching a verdict. Reports hold selected events in memory, so filter dense telemetry first.

### What the estimate means

```text
offset_us[i] = mid_us[i] - 1000 × obs_ms[i]           for obs_ms > 0
zero_us      = round(median(offset_us))
video_s      = (event_us - zero_us) / 1,000,000
spread_us    = max(offset_us) - min(offset_us)
```

Startup probes can read zero before the encoder advances. They are excluded. Repeated positive durations are allowed if the clock progresses overall. The median limits isolated outliers. The model assumes a fixed offset and equal clock rates. It does not correct oscillator drift, infer file changes or validate frame presentation timestamps.

A `bracketed` event falls between the first and last usable probe. `extrapolated` lies outside that observed span. Neither tag states frame accuracy. Spread and maximum round trip describe the probes. They do **not** bound total timing error. Compare identifiable cues near the start and end of the actual file before making fine timing claims. A one-frame claim needs a more precise measurement than a broad review window.

### When to stop or qualify a result

| Signal | Response |
| --- | --- |
| Missing/zero-only anchors, backwards time, explicit pause or stalled clock | Keep raw layers separate. Recover segment boundaries and valid anchors before retrying. |
| `source_flagged`, `track_unverified`, `stored_offset_differs` | Inspect the original warnings, stream validity and estimator before using this result. |
| `unknown_duration`, `duration_overridden`, `anchor_past_end` | Check finalization, file identity and measured duration. |
| `single_anchor`, `missing_rtt` | Use coarse navigation only. Check an independent cue. |
| `offset_spread`, `slow_probe` | Inspect residuals, load and clock continuity. The default 100 ms review flag is adjustable with `--review-ms`. Pick a value appropriate to the decision. |
| `empty_log`, `missing_metrics`, `no_review_windows` | Check coverage, units, thresholds and logging health. No selected event alone proves nothing about the absence of a fault. |

A seek window is a navigation aid. Watch the actual media and a comparable normal interval. Preserve the distinction between a logged spike, a recorded hitch and the user's experience.
