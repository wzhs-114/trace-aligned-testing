# Audio session investigation

A Windows meter reports how much signal the session exposed. The Windows mixer slider, the Windows mute flag, game settings, audio in the finalized recording and the listener's experience are separate observations. Read the existing evidence first. These tools never write a mixer setting, open a microphone or store audio samples. OBS can independently record audio and video when explicitly selected.

## Existing evidence

Run from the skill directory. Choose a single run containing either native `audio.csv` with `session.json` or an original [Web Audio QA](https://github.com/wzhs-114/arknights-web-audio-qa) export with `sessions.csv` and `peaks.csv`. Keep matching `recording.json` and `result.json` beside it if available. The adapter ignores titles, file paths, account data and free-form event descriptions.

```sh
python scripts/capture.py audio DIR
python scripts/capture.py audio DIR --video-range 3.2 7.5 --json
python scripts/capture.py review RUN --audio-threshold 0.00001 --json
```

- `audio` works on both formats. `review` joins the native recording with other signals. Use `--video-range START END` only when both limits are known in recording seconds. The start is inclusive and the end exclusive. An unreliable clock rejects this option. Without bounds, the native report uses the measurement interval and the external report uses the available session observations. Check extrapolated or outside-video events separately.
- A legacy export changes mixer state only when `sessions.csv` says so. Match each peak to the most recent present state for its numeric ID at or before its timestamp. Never fill from the future. Unattributed peaks are skipped and flagged. An interrupted, changed or unreliable recording retains observations in sampler time. Original warnings and simulated runs remain flagged.
- `roles` separates `target`, `game` and `web`. Counts refer to session observations. Consult `sessions` for each numeric ID when a role has several sessions. `first_mixer` and `last_mixer` hold the initial and final observed activity, volume and mute state inside the selected range. `above` counts readings strictly greater than the threshold, default 0.00001. The denominator `valid` includes measured zeros. `missing` counts unavailable meter readings. An absent session is a separate condition. The report preserves finite peaks above one with a warning. Do not infer clipping from that alone.
- `audio_above` is the first observation above threshold after a baseline or gap, or a crossing from below. `baseline=true` means the onset time is unknown. `audio_mixer_change`, `audio_peak_missing`, `audio_removed` and `audio_gap` are independent review cues. `above_while_muted` describes observed meter activity. It does not establish audibility. Use a known control and inspect the final recording separately.

## Live, read-only measurements

Check [dependencies and optional paths](optional-tools.md). Select one verified application PID. For a game profile use the **game's main PID**, never the launcher, an arbitrary renderer or the web service alone. These are examples for a previously authorized trial. Replace the PID, choose a fresh folder and start with a short pilot.

```sh
python scripts/capture.py doctor --collect audio --pid 1234
python scripts/capture.py record --collect process,audio --pid 1234 --duration 10 --allow-audio --out runs/meter-01
python scripts/capture.py record --collect audio --pid 1234 --audio-profile endfield --allow-audio --duration 15 --out runs/web-01
```

- `pid` checks the target's playback sessions across render devices. Shared or unverified session ownership is excluded. `arknights` and `endfield` use only the reviewed project's Windows session scanner. It examines process relationships, creation times and Qt service arguments. Only the selected game instance and its verified audio service enter the CSV. An unrecognized parent chain cannot establish web audio attribution.
- No volume synchronization, interventions, game modification, automatic hotkeys or foreground inspection. During scan the adapter may enumerate devices, sessions and relevant process metadata. Saved rows contain a run-local ID, role, time, presence, active status, mixer volume, mute and peak. The manifest records the target PID. Keep them private.
- The inventory runs independently of the meter loop. Session state can lag its refresh. A stale inventory interrupts capture. Default `--audio-interval` is 0.025 seconds, valid range 0.005–1. Short spikes can fall between reads. An idle session can provide a valid zero. A missing meter cannot. The runner waits for a valid measurement before starting OBS, so put the target into a known working state first.
- To investigate a suspected setting mismatch, reproduce a fixed action with one setting changed, then restore the baseline and repeat. Compare the same passage and separate main-session mute from in-game mute. For crackles or scheduling stalls, add frame/process evidence as appropriate. Consider [WPR Audio](system-traces.md) only with separate system-wide authorization.

[Windows peak meter](https://learn.microsoft.com/en-us/windows/win32/api/endpointvolume/nf-endpointvolume-iaudiometerinformation-getpeakvalue) · [Session owner and shared sessions](https://learn.microsoft.com/en-us/windows/win32/api/audiopolicy/nf-audiopolicy-iaudiosessioncontrol2-getprocessid) · [Web Audio QA measurement method](https://github.com/wzhs-114/arknights-web-audio-qa/blob/1ecc066362d4e21fbb70734663c9e14e0c95819f/docs/method.md)
