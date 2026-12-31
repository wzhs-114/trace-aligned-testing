# System and process evidence on Windows

## Choose the narrowest source

For CPU, GPU or I/O amounts in one application, prefer [process counters](windows-metrics.md). For file or registry operations from an existing record, import a filtered ProcMon CSV. For a short thread wait, DPC/ISR, audio, graphics or storage investigation, consider a separate WPR trial. System traces can include information from unrelated applications. Obtain authorization for the wider scope and keep ETL, PML and original exports private.

## Windows Performance Recorder

```sh
python scripts/capture.py doctor --collect wpr --wpr-profiles CPU,GPU
python scripts/capture.py record --collect wpr --wpr-profiles CPU,GPU --allow-system-trace --duration 10 --out runs/wait-01
```

Use an already authorized elevated shell. Check free disk space, trace overhead and the profiles exposed by the local recorder. Do not grant privileges or modify tracing policy for the operator. File-mode traces can grow quickly. Keep runs short.

- Supported built-ins are `CPU`, `GPU`, `DiskIO`, `FileIO`, `Audio`, `Video`, `Registry` and `Power`. Default detail is `.light`. Select `.verbose` only when it changes the decision. Check an unfamiliar profile with `wpr -profiledetails NAME.light`.
- A fresh random instance name and QPC calibration are saved in `wpr-start.json`. The adapter starts only that named session and stops it on success or interruption after acknowledgement. There is no blanket cancel or forced takeover.
- On timeout, check the exact instance name from the start receipt using `wpr -status -instancename NAME`. Verify ownership with the operator before recovering it. Preserve `wpr-parts/` and any ETL. Do not repeat start to test whether a previous request worked.
- `wpr-stop.json` contains the time brackets of the commands. Open the resulting `trace.etl` in Windows Performance Analyzer. A nonempty trace is evidence that a file was produced. Check providers, actual events and dropped records separately.
- Cross-reference only a known common marker or an ETL export containing absolute native QPC ticks. Use `(tick − qpc0) / qpc_hz` for session seconds. A WPA view's relative axis can have a different zero. Do not treat the WPR command return time as an exact trace origin.

See the [WPR command reference](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/wpr-command-line-options) and [Windows Performance Analyzer](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/windows-performance-analyzer).

## Process Monitor exports

[Process Monitor](https://learn.microsoft.com/en-us/sysinternals/downloads/procmon) can log file, registry and process activity. The adapter imports an operator-selected export. It never installs the driver, starts global monitoring, changes filters or terminates an existing instance.

1. Filter to the target process and a single continuous run. Export a UTF-8 comma-separated CSV with `Time of Day`, `PID`, `Operation` and `Result`. Numeric relative seconds are also supported with `--time-col`. Preserve the source ordering and its header.
2. Identify one unmistakable event seen in both sources. The CSV record number counts the header as 1, and `--anchor-us` is the matching session time in microseconds. Use a second marker later in the run to test consistency. If there are no such markers, keep the timeline separate.
3. With real marker values, convert the selected PID. The example uses PID 42 and placeholders for its markers.

```sh
python scripts/capture.py import-procmon export.csv --out runs/map-01/procmon.csv --pid 42 --anchor-record 3 --anchor-us 3000000 --check-record 12 --check-us 8000000
python scripts/capture.py review runs/map-01 --json
```

- Output contains only session time, PID, operation, result, source record, marker count and second-marker residual. It omits file paths, registry contents, process names, command lines and event details. Unrecognized text is replaced. Keep even this derivative private until reviewed.
- One marker carries an uncertainty warning. Two markers must advance and agree within `--tolerance-ms` (default 100). A mismatch is a signal to check clock types, timezone changes, pauses, wall-clock adjustments and file identity. The importer does not fit a drift curve.
- One midnight boundary is supported for time-of-day exports. For multi-day or ambiguous clocks, split the source and re-anchor. An operation near a hitch is a lead for a controlled test. It cannot establish which thread blocked or why.
