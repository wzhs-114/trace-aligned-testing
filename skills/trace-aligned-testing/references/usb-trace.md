# USB transfer events on Windows

Use `usbtrace` only for a short, explicitly authorized **system-wide** timing investigation. Choose the USB presence collector for connection changes and the supported controller collector for gamepad input. This collector cannot read a button value, decode the data on a bus, or measure physical latency.

## Scope and setup

- Check authorization for a machine-wide trace with the operator. It can include unrelated devices even when a PID is supplied for another collector. Require `--allow-system-trace` in an already authorized elevated shell. There is no elevation prompt or driver installation.
- The doctor queries registered Microsoft USBXHCI, UCX and USBHUB3 providers and verifies their GUIDs and `HeadersBusTrace` keyword. Declaring a keyword does not guarantee matching events on a particular controller. Other USB stacks can be invisible.
- The collector requests only the `0x40` header keyword. It never requests `PartialDataBusTrace` or `FullDataBusTrace`. Some provider definitions share multiple keyword bits. The reader checks header membership and exports only system event metadata. The original ETL still contains private machine information. Keep it local.
- Keep tests short. Use an idle baseline and a repeatable change, with no unrelated plug/unplug operations. The collection budget is at most 300 measurement seconds plus bounded startup and cleanup. The sequential ETL cap is 128 MB. A busy bus can exhaust a budget much sooner.

## Outputs and limits

1. `usb-start.json` records the random session name, selected providers, requested mask and time budget. The recorder issues direct `logman ... -ets` operations. Only an acknowledged start is paired with a stop for that name. If the start or stop acknowledgement is lost, verify the saved session name against the local trace status before deciding how to recover. Never stop an unrelated trace.
2. `usb.etl` is the private evidence. A missing, empty or prematurely closed trace requires review. Export failure does not remove it.
3. `usbtrace.csv` contains `t_us,provider,event_id,opcode`. The Windows Event Log reader uses the event's UTC time and the recorded UTC anchor to estimate session microseconds. Check the end-clock residual. An observed UTC shift above 100 ms blocks conversion. A smaller residual cannot guarantee accuracy. The reader stops on malformed timestamps, an empty matching set, a 60 s conversion timeout or more than 200,000 matching records.

Count rows as **provider events**. A single transfer can have multiple associated events. Overlapping devices, duplicate layers and missing records make event counts unsuitable as packet counts, throughput, per-device attribution or matched request durations. A gap can come from buffering or dropped events. Corroborate a timing hypothesis with an independent device-specific signal and a control.

## References

[Microsoft USB tracing keywords](https://learn.microsoft.com/en-us/windows-hardware/drivers/usbcon/how-to-capture-a-usb-event-trace) · [Direct logman traces](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/logman-create-trace) · [Forward-only ETL queries](https://learn.microsoft.com/en-us/windows/win32/api/winevt/ne-winevt-evt_query_flags)
