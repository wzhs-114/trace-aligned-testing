# OBS recording in a live run

Use the optional `obs` collector when the decision needs visual or audio evidence. To review an existing file, go straight to [alignment](alignment.md). The live collector adds a real recording action and can change frame pacing.

## Before starting

1. Confirm permission to record this target. Use the existing local connection without raising OBS or opening a preview. Check the intended sources, masks, audio routing, space and output folder using available evidence. If OBS is unavailable, report the gap. The collector never launches OBS or changes settings. Check a short pilot for unexpected overlays and verify content before relying on it.
2. Use a local **obs-websocket 5.5 or later in the 5.x series**, RPC 1. Version 5.5 added [RecordFileChanged](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md#recordfilechanged), which is needed to detect a file split even if the elapsed timer keeps advancing. This is the plugin's protocol version, separate from the OBS Studio version.
3. Only this collector needs the optional [websockets](https://websockets.readthedocs.io/en/stable/reference/sync/client.html) Python package, version 15 or newer. The capability check verifies the local client only. It sends no requests and reads no OBS configuration.
4. Prefer a server with authentication. Supply `OBS_WEBSOCKET_PASSWORD` through the local process environment. Keep the password out of chat, command arguments, files and screenshots. The collector answers the server's authentication challenge, never sends the plaintext password and never tries to disable authentication.
5. Select the OBS collector and explicitly authorize it with `--allow-obs`. Set `--obs-scene` to the exact program scene name for target verification. A scene name does not verify the window or pixels inside it. A server that declares no authentication requires this scene check, gets no credentials and generates `obs_unauthenticated_loopback`. The client only connects to `127.0.0.1`, with proxies disabled. The default port is 4455 and the default polling interval is 0.5 seconds.

Run from the installed skill directory. The first command only checks the dependency. The second starts a real 10-second recording with the example scene `QA`. Choose a new output directory for each run and use the actual program scene.

```sh
python scripts/capture.py doctor --collect obs
python scripts/capture.py record --collect obs --out runs/new --duration 10 --allow-obs --obs-scene "QA" --obs-port 4455 --obs-interval 0.5
```

## What happens during a run

- The coordinator starts the selected samplers first. OBS must be idle and the program scene must match. The client issues `StartRecord` once and waits for a successful reply, a start event and a positive clock observation before signaling readiness.
- [AnchorLog](../scripts/anchors.py) brackets [GetRecordStatus](https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md#getrecordstatus) on the same monotonic clock as the other collectors. The final probe covers the end of the measurement. A stalled or decreasing clock cannot produce a complete result.
- A pause, file split or scene change invalidates the continuous segment. The collector retains earlier anchors and attempts to stop only a recording that it can still identify as its own. A manual stop, unexpected restart, reconnect, unverified status or lost connection prevents automatic takeover. There is no retry of `StartRecord` or `StopRecord`.
- OBS offers no atomic session-specific stop token. Keep manual controls, other clients and automatic rotation idle during the test. A change between the final status check and the stop request can race the controller.

## Review and recovery

| Evidence or warning | Action |
| --- | --- |
| `clock.csv` | Use the same run's event CSV with [align.py](../scripts/align.py). Keep the original pair together. |
| `obs.json` | Private sidecar with the returned media location, last observed duration, positive sample count and completion flags. The video stays in the OBS output directory. Do not publish this file. |
| `obs_busy`, `obs_scene_mismatch`, `obs_scene_required` | Check the existing recording and intended scene manually. Leave other sessions alone. |
| `obs_password_required`, `obs_unsupported_server`, `obs_handshake_failed` | Check local authentication and plugin version. Never paste a password into an agent prompt. |
| `obs_segment_boundary`, `obs_stalled`, `obs_output_unknown` | Check the original files and clock coverage. Do not map an entire run across a boundary. |
| `obs_check_recorder`, `obs_timeout`, `obs_identity_lost` | Inspect the OBS indicator immediately. Recording may still be active. Identify the owner before touching the controls. |

A complete protocol exchange confirms only the capture lifecycle. The sidecar leaves `media_verified` false. Check finalization, expected streams and a shared cue near both ends of the actual video. Measure the finalized media length separately from the last status reading. Use a separate sampler-only comparison if recording overhead could change the conclusion.
