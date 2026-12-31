# Windows process and device metrics

Choose `process` to ask **which application consumed resources**. Choose `hardware` only for a device-wide question such as sustained thermal or power changes. Both write ordered UTF-8 CSV using the session's `t_us`. `sample_us` is the duration of a read, not a guarantee of timing precision. Neither requires a driver installed by this skill. Keep the default 0.5 s interval for a first pass. A half-second series cannot diagnose a single 20 ms stall.

## Process counters

Select one current PID. Confirm the rendering process when a launcher spawns children. The collector uses a query handle to the original process. If it exits, preserve the partial run and identify a new target before starting a separate run. Descendants are not included.

`process.csv` has one row per poll. Use `--time-col t_us --unit us` with the alignment helper.

| Field | Interpretation |
| --- | --- |
| `pid`, `window_us` | Target and actual time since the previous sample |
| `cpu_percent` | Kernel plus user CPU time as a percentage of capacity across all active logical CPUs. One busy logical CPU on a 20-thread machine contributes about 5%. |
| `working_set_bytes`, `private_bytes` | Resident working set and private commit. Shared pages can contribute to the former. |
| `io_read_bytes`, `io_write_bytes` | Process transfer deltas during this window. They can include pipes, network and device operations. They do not demonstrate physical disk I/O. |
| `gpu_dedicated_bytes`, `gpu_shared_bytes` | Target PID memory usage summed across matching adapter instances, in separate memory categories. |
| `gpu_3d_percent` | Busiest matching 3D engine for this PID, including a high-priority 3D engine. Copy and video engines are excluded. |

The first poll establishes baselines for CPU, transfers and GPU engine utilization. A single-row run keeps the initial memory readings and reports `no_rate_sample`. Empty fields denote unknowns. Zero means an actual zero. For throughput, divide transferred bytes by the measured window in seconds. Compare adjacent readings before inferring a trend. Rate counters can be coarse over short windows. During a narrow comparison, discard rate windows that straddle its boundary.

GPU sampling uses Windows PDH with the PID in the counter paths. Driver support varies. A process with no active graphics context may have no matching instances. Unavailable GPU readings leave CPU, memory and transfer data usable. `process_metrics_incomplete` identifies missing fields in the summary. Disable GPU collection if only CPU and process memory matter.

## Hardware sensors

Run a single read-only check from the installed skill directory. Choose the metric that answers the user's question. For GPU throttling, for example, require temperature and clock speed together.

```sh
python scripts/capture.py doctor --collect hardware --hardware-require gpu_temp_c --hardware-require gpu_clock_mhz
python scripts/capture.py record --collect hardware --hardware-require gpu_temp_c --hardware-require gpu_clock_mhz --duration 30 --out runs/heat-01
```

### Decide from the result

- **Usable** — Check `source`, `metrics` and any `fallback`. Default `auto` prefers the current RTSS OverlayEditor panel, then checks MSI Afterburner if needed. Without requirements one valid reading suffices. Repeat `--hardware-require` for each essential metric. Pin `--hardware-source rtss` or `--hardware-source afterburner` for a controlled comparison.
- **Installed but unavailable** — Check whether the monitor is running and OverlayEditor publishes the requested field in shared memory. A hidden on-screen display (OSD) can still publish data. Leave visibility unchanged. Check the actual readings and refresh status. If the hidden feed is unavailable, try a running Afterburner or an existing timestamped export. PresentMon provides frame timing independently. For a portable installation use `--rtss-root "C:\Tools\RTSS"`.
- **Unfamiliar layout** — Read `OverlayEditor.cfg` and the selected `.ovl` under `Plugins\Client\Overlays`. Match HAL source IDs and units to the numeric output. Direct numeric macros and simple aligned tables are supported. Do not guess from layer positions, mixed providers, charts or custom formulas. Report any unresolved gap without changing the layout.
- **Missing software** — Prefer an existing working monitor. If installation is necessary, obtain approval and use [RTSS from Guru3D](https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/) or [Afterburner from MSI](https://www.msi.com/Landing/afterburner/graphics-cards). The skill supplies no vendor assets and never starts, installs or configures these tools.

### Interpreting hardware.csv

Check `sampling.hardware_source` in `session.json` and filter by **metric, gpu_index and slot**. A segment keeps one source. An interrupted feed needs a fresh segment. Zero is valid. A blank value is missing. Device readings cannot attribute heat or power to a single process.

- RTSS reads formatted HAL values from OverlayEditor shared memory v2.20+ in the background. The slot is the layout's Source number, GPU1 maps to index 0, and memory formatted with `x/1024` is converted back to MB with display rounding. `poll_age_s` stays blank. `rtss_refresh_unconfirmed` means no global OSD update was observed during capture. Even an advancing OSD clock cannot date individual sensor readings.
- Afterburner uses MAHM v2 entries. A global GPU index is blank. `poll_age_s` uses whole seconds and the reader rejects future polls or those older than ten seconds.

Common keys include `cpu_temp_c`, `gpu_temp_c`, `gpu_power_w`, `gpu_clock_mhz`, `gpu_load_percent` and `gpu_memory_mb`. Check a short sample against the source configuration when identity or units are unclear. Use `t_us` for sustained trends.

## Reference points

[CPU time](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes) · [Process memory](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo) · [I/O transfers](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getprocessiocounters) · [PDH arrays](https://learn.microsoft.com/en-us/windows/win32/api/pdh/nf-pdh-pdhgetformattedcounterarrayw) · [GPU engine accounting](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/)
