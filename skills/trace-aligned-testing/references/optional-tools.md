# Optional tools for haptics and audio

Offline replay uses only Python 3.10+ and the installed skill. A fresh install contains neither external project. Run from this skill directory. Keep captures outside the installation so an upgrade cannot overwrite evidence.

## Choose a source

| Need | Select | Required locally |
| --- | --- | --- |
| Replay a previously measured controller segment | `controller DIR` | [Input and optional haptic block logs](controller.md) |
| Replay web audio QA or native audio rows | `audio DIR` | [Meter data](audio.md) |
| Live left and right feedback levels | `--collect haptics --allow-haptics` | Windows, one compatible DualSense playback endpoint, verified HapticTrace engine |
| Live input alongside feedback | Include `gamepad` and `--allow-gamepad` | The same wired controller and `hidapi` in the active Python environment |
| Monitor one application's output level | `--collect audio --pid 1234 --allow-audio` | Windows, `pycaw`, `comtypes` and `psutil` |
| Distinguish a game from its embedded web service | Add `--audio-profile endfield` or `--audio-profile arknights` | The verified Web Audio QA source in addition to the meter dependencies |

## Resolve external projects

1. Try the relevant `doctor` command below. A failed check identifies the unavailable dependency. Never silently omit it or infer a zero result. Read-only analysis of existing recordings can proceed separately.
2. If absent, offer the matching source link and explain what it will read. Obtain authorization for downloading or installing missing software. The skill never downloads, upgrades or installs a dependency. It will not execute an unrecognized version.
3. Use an absolute local directory from a trusted source. Individual flags take precedence over the environment variables `TAT_HAPTICTRACE` and `TAT_AUDIO_QA`, followed by optional per-user links. The parent directory containing a project and the executable itself are not valid roots. There is no disk-wide scan.

| Flag | Verified source | Root contains |
| --- | --- | --- |
| `--haptictrace` | [HapticTrace v0.2.0](https://github.com/wzhs-114/HapticTrace/releases/tag/v0.2.0), extracted source or Windows distribution | `engine/signals.py` and `engine/wasapi.py` |
| `--audio-qa` | [Web Audio QA at 1ecc066](https://github.com/wzhs-114/arknights-web-audio-qa/tree/1ecc066362d4e21fbb70734663c9e14e0c95819f) | `audio_link.py` |

```powershell
python scripts/capture.py doctor --collect haptics --haptictrace "C:\Tools\HapticTrace"
python scripts/capture.py doctor --collect audio --audio-profile endfield --audio-qa "C:\Tools\arknights-web-audio-qa"
```

Use the same interpreter for the preflight and the capture. If the audio project already has its dependencies, use its virtual environment's Python. For a fresh Windows environment, the [audio project's pinned requirements](https://github.com/wzhs-114/arknights-web-audio-qa/blob/1ecc066362d4e21fbb70734663c9e14e0c95819f/requirements.txt) specify the tested meter dependencies. Additional sources can require other packages, including `hidapi` for input and `websockets>=15` for OBS. Use an isolated environment and add only the selected dependencies after approval. Haptic levels alone need neither package.

## Remember a location only when requested

The optional command below stores just the verified directory paths in `~/.trace-aligned-testing/providers.json`. Either flag can be used alone. It never launches the target app, starts collecting or installs packages. Repeating the same link is safe. The command refuses to replace a different path. A single run can override it with the explicit path flag. To unlink or move a tool, review that local JSON and remove or update the relevant key (`haptictrace` or `audio_qa`). Keep those paths private.

```powershell
python scripts/capture.py link --haptictrace "C:\Tools\HapticTrace" --audio-qa "C:\Tools\arknights-web-audio-qa"
```

The [loader](../scripts/core/providers.py) checks the selected files against reviewed SHA-256 values on every use, allowing only CRLF normalization. It runs the checked bytes in memory without adding the external directory to the Python module path. A newer release with changed code needs review and a new verified digest. Do not edit pins to silence a mismatch. The check covers the selected sources, never the interpreter, site packages or driver behavior.

## One recording owner

Use the skill's [runner](runner.md) to coordinate the test. Only the `obs` collector can start or stop OBS. Neither adapter starts an external workbench, registers shortcuts, toggles mute or opens a second input reader. For already running tools, keep their own recording separate. Reuse their logs after the run, and join clocks only with explicit evidence.

The Windows audio meter uses a multithreaded COM apartment. HapticTrace initializes a single-threaded apartment. Both the haptic preflight and live recorder use dedicated threads. An embedding application should call the runner instead of sharing native endpoint handles between the two tools.
