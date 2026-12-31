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

On Windows with MSI Afterburner monitoring already active, `hardware` opens the MAHM v2 shared mapping with read access only. It never launches a program, changes clocks or modifies monitoring settings. See [MSI's monitoring guide](https://www.msi.com/support/technical_details/VGA_MSI_Utility_AfterBurner). The field layout is documented in the local SDK's `Include/MAHMSharedMemory.h`. No SDK files are required in the skill.

`hardware.csv` uses a long table. Multiple sensors can share one `t_us`. Filter by **metric, gpu_index and slot** before thresholding `value`, otherwise units may be mixed. An empty GPU index means a global source. Slot numbers distinguish repeated sources such as per-core CPU readings and are local to one stable monitor configuration.

- Common metrics include `gpu_temp_c`, `gpu_memory_temp_c`, `gpu_load_percent`, `gpu_clock_mhz`, `gpu_power_w`, `cpu_temp_c` and `cpu_load_percent`. The exact set depends on the active monitor and units.
- `unit` is a recognized unit. Unknown source IDs or units are skipped. Unavailable sentinel and non-finite readings leave `value` blank. No configurable labels, serial numbers or free-form device strings are exported.
- `poll_age_s` is estimated from the monitor's whole-second wall clock. A faster reader may repeat the same underlying measurement. Use `t_us` for the observation time. Never assign a precise frame to a temperature reading.
- A future poll, a poll older than ten seconds, a disappearing mapping or a changed sensor layout interrupts collection. Check monitor settings and use a fresh run. Device-wide readings do not attribute power or temperature to any individual process.

## Reference points

[CPU time](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes) · [Process memory](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo) · [I/O transfers](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getprocessiocounters) · [PDH arrays](https://learn.microsoft.com/en-us/windows/win32/api/pdh/nf-pdh-pdhgetformattedcounterarrayw) · [GPU engine accounting](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/)
