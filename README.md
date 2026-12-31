# Trace-Aligned Testing

[简体中文](README.zh-CN.md) · [Skill](skills/trace-aligned-testing/SKILL.md) · [Capture guide](skills/trace-aligned-testing/references/capture.md) · [Log formats](skills/trace-aligned-testing/references/alignment.md)

**Find the moment in the recording that matches a spike in the log.** This Agent Skill helps a coding agent plan an on-device test, coordinate an existing recorder and sampler, and give a human the shortest useful set of intervals to review.

![Three synthetic slow frames at 8.40, 8.62 and 18.25 seconds result in two review windows totaling 4.22 seconds.](docs/review-windows.svg)

## Try the example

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

## Install the skill

In Codex, ask the built-in installer to fetch the skill directory.

```text
$skill-installer install https://github.com/wzhs-114/trace-aligned-testing/tree/main/skills/trace-aligned-testing
```

For a manual install, copy [`skills/trace-aligned-testing`](skills/trace-aligned-testing) into `$CODEX_HOME/skills/` (typically `~/.codex/skills/`). Check for an existing copy before replacing anything. Restart Codex if the skill list has not refreshed. Other Agent Skills hosts can use the same self-contained directory. The example inputs and tests stay in the repository.

### Three ways to ask

> **Review existing evidence** — Use $trace-aligned-testing on this recording and frame-time log. Find the shortest intervals I should replay. Tell me which claims still need a control.

> **Design a run** — Use $trace-aligned-testing to test whether recording changes frame pacing. Give me the smallest useful comparison and a short operator card. Planning only.

> **Connect an existing sampler** — Use $trace-aligned-testing to add a single start/stop action to my current recorder and controller logger. Preserve partial results if the recorder disconnects. Do not start a live recording.

The skill guides the agent through existing capture interfaces. The included [command-line tool](skills/trace-aligned-testing/scripts/align.py) is offline. It reads a clock and a CSV, prints a report and leaves the originals alone. No OBS credentials, network calls, capture driver or automatic device control are involved in running it.

If your project already queries OBS, the optional [AnchorLog](skills/trace-aligned-testing/scripts/anchors.py) adapter can write a clock CSV as the capture runs. The host keeps control over connection, recording and segment changes. See the [integration example](skills/trace-aligned-testing/references/capture.md#optional-python-adapter).

## Use your own data

Each recording segment needs time anchors and a log on the same monotonic clock. Use an existing `sync.json`, `recording.json` or normalized clock CSV. A second example shows microsecond input events, including events outside the clip.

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

[MIT license](LICENSE). For a bug report, include a minimal synthetic clock and a few event rows. Keep real footage, private window titles and credentials local.
