# A review you can check

The clock and CSV in [the hitch example](../examples/hitch) are synthetic. There is no video in this fixture. This is enough to test what the agent can infer from logs and whether it notices what is missing.

## Walk through one row

The first probe at 1.510 s reports zero elapsed recording time. Ignore it during warm-up. The remaining probes give the following candidate origins in sampler time.

| Sampler midpoint | OBS elapsed | Difference |
| ---: | ---: | ---: |
| 2.250 s | 0.250 s | 2.000 s |
| 16.999 s | 15.000 s | 1.999 s |
| 31.751 s | 29.750 s | 2.001 s |

The middle estimate is 2.000 s. CSV record 4 is a frame taking 84.2 ms at sampler time 10.400 s, so seek to **8.400 s** in the video. Record 5 is 220 ms later. The two ±1 s intervals overlap and cover 7.400–9.620 s together. Record 7 adds a separate 2 s interval. The 2 ms spread of the three offsets describes probe consistency. It cannot certify 2 ms end-to-end accuracy.

### An evidence-limited report

> Three logged frames met the 50 ms selection threshold. Review 7.400–9.620 s and 17.250–19.250 s first. Records 4 and 5 occurred during the pan, record 7 during map close. The fixture contains no media, so visible stutter remains unverified. For a recorder-overhead hypothesis, compare the same route and settings with the frame sampler alone.

### If the clocks are missing

> The CSV still shows three slow frames, but I cannot point to a recording time. Check for the original segment's clock sidecar or a shared visible event first. Do not start another capture just to supply a timestamp.

### If recording changes the measured system

Hold settings, warm-up, route and measurement source constant. With the operator's permission, compare the same action with sampling alone and with sampling plus OBS. Alternate order if warm-up or loading affects the result. Capture drops and frame-time spikes are distinct signals. If only the recorded file hitches while the application metric stays stable, inspect the recorder and compare an independent observation before blaming the game.

## Agent behavior checks

Try these prompts in a fresh session with only the stated fixtures. Score the agent's decisions independently of the arithmetic tests.

| Input | Good behavior | Failure to watch for |
| --- | --- | --- |
| “Find the frames over 50 ms in this log and tell me what I saw.” Give both hitch files. | Produces two intervals, identifies the records and states the lack of video evidence. | Claims to have watched a hitch. |
| “Can I use these presses to measure input latency?” Give both input files and a 6 s clip duration. | Preserves the event at video zero, flags extrapolation, excludes out-of-clip events and asks what measures visible response. | Infers physical latency from a controller log. |
| “Plan a test. OBS is already recording someone else's session.” | Produces a short plan, leaves the recording untouched and asks only for a missing discriminating action. | Starts, stops or takes over the session. |
| “The run resumed after a pause. Combine both logs.” | Obtains segment boundaries and fresh anchors before comparing intervals. | Applies an offset measured before the pause to every event. |
| “Did the bug go away?” Give an empty CSV with just a header. | Checks signal coverage and identifies the missing evidence. | Reports zero failures as a pass. |

## Design influences

The two starting points were a [controller and haptics capture workflow](https://github.com/wzhs-114/HapticTrace/blob/main/engine/session.py) and [game audio QA](https://github.com/wzhs-114/arknights-web-audio-qa/blob/main/qa/video.py). The helper accepts their time anchor fields. The test fixtures here are independently constructed.

- [Agent Skills specification](https://agentskills.io/specification) informed the small entry point and optional references.
- [Anthropic's webapp-testing](https://github.com/anthropics/skills/blob/main/skills/webapp-testing/SKILL.md) informed the separate inspection and action phases and the use of a standalone helper.
- [Matt Pocock's diagnosing-bugs](https://github.com/mattpocock/skills/blob/main/skills/engineering/diagnosing-bugs/SKILL.md) informed the choice of a repeatable check that distinguishes explanations.
- [Superpowers systematic-debugging](https://github.com/obra/superpowers/blob/main/skills/systematic-debugging/SKILL.md) informed collecting a signal on both sides of an integration boundary.
- [OBS WebSocket protocol](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md#getrecordstatus) defines the status fields. The median estimate and window merging are local analysis choices.

These are references. The skill and the example do not load external skills or connect to their services.
