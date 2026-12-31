#!/usr/bin/env python3
"""Select collectors, record one continuous test, or review existing evidence."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import sys

# A script installed as part of an Agent Skill must also work from an unrelated
# working directory under Python's -I isolated mode.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.session import COLLECTORS, inspect, record, write_new


def selection(value):
    names = [n.strip() for n in value.split(",")]
    if any(n not in COLLECTORS for n in names) or len(set(names)) != len(names):
        raise argparse.ArgumentTypeError("select distinct names from " + ", ".join(COLLECTORS))
    return names


def _sources(parser, mandatory):
    parser.add_argument("--collect", type=selection, required=mandatory,
                        help="comma-separated names from " + ", ".join(COLLECTORS))
    parser.add_argument("--pid", type=int, help="one live process for process/frames")
    parser.add_argument("--presentmon", help="absolute path to a trusted PresentMon 2.x console")
    parser.add_argument("--usb-id", help="VID:PID for usb/gamepad only, unavailable with system-wide usbtrace")
    parser.add_argument("--wpr-profiles", default="CPU",
                        help="built-in profiles, e.g. CPU,GPU or CPU.verbose,DiskIO")


def _review_options(parser):
    parser.add_argument("--frame-ms", type=float, default=50, help="candidate threshold, default 50 ms")
    parser.add_argument("--cpu-at-least", type=float, help="optional CPU sample threshold in percent")
    parser.add_argument("--before", type=float, default=1, help="seconds of earlier context (default 1)")
    parser.add_argument("--after", type=float, default=1, help="seconds of later context (default 1)")


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = cli.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return sub.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)

    check = command("doctor", "Check local capabilities without recording. Omit --collect to inspect all.")
    _sources(check, False)
    live = command("record", "Start only selected sources and write a fresh private folder.")
    _sources(live, True)
    live.add_argument("--out", type=Path, required=True, help="new run directory, must not exist")
    live.add_argument("--duration", type=float, required=True, help="seconds after all sources are ready")
    live.add_argument("--interval", type=float, default=0.5, help="process and hardware interval in seconds")
    live.add_argument("--startup-timeout", type=float, default=20, help="seconds per startup phase")
    live.add_argument("--no-gpu", dest="gpu", action="store_false", help="omit process GPU counters")
    live.add_argument("--allow-obs", action="store_true", help="authorize starting an idle local OBS")
    live.add_argument("--obs-port", type=int, default=4455)
    live.add_argument("--obs-scene", help="require an exact current program scene match")
    live.add_argument("--obs-interval", type=float, default=0.5)
    live.add_argument("--allow-gamepad", action="store_true", help="authorize supported USB gamepad reads")
    live.add_argument("--allow-system-trace", action="store_true", help="authorize system-wide ETW sources")
    _review_options(live)
    review = command("review", "Recompute candidate windows from a finished session without recording.")
    review.add_argument("run", type=Path)
    review.add_argument("--json", action="store_true", help="include all events, ranges and record numbers")
    _review_options(review)
    review.set_defaults(frame_ms=None, before=None, after=None)
    pad = command("controller", "Reconstruct presses and nearby haptic blocks for one controller segment.")
    pad.add_argument("run", type=Path)
    pad.add_argument("--window-ms", type=float, default=200)
    pad.add_argument("--sample-rate", type=int, default=48000)
    frames = command("import-frames", "Convert an existing PresentMon CSV using a measured QPC origin.")
    proc = command("import-procmon", "Convert one PID from a marked Process Monitor export.")
    for p in (frames, proc):
        p.add_argument("source", type=Path)
        p.add_argument("--out", required=True, type=Path, help="new CSV filename")
        p.add_argument("--pid", required=True, type=int)
    frames.add_argument("--qpc0", type=int, required=True, help="session start in native counter ticks")
    frames.add_argument("--qpc-hz", type=int, required=True)
    proc.add_argument("--time-col", default="Time of Day")
    proc.add_argument("--anchor-record", type=int, required=True, help="CSV record, including header as 1")
    proc.add_argument("--anchor-us", type=int, required=True, help="same marker in session microseconds")
    proc.add_argument("--check-record", type=int)
    proc.add_argument("--check-us", type=int)
    proc.add_argument("--tolerance-ms", type=float, default=100)
    return cli


def _review(args):
    if args.command == "review":
        from core.review import read_session
        prior = read_session(args.run)
        saved = prior.get("selection", {}) if isinstance(prior, dict) else {}
        if not isinstance(saved, dict):
            raise ValueError("invalid selection metadata")
        for key, default in (("frame_ms", 50), ("before", 1), ("after", 1), ("cpu_at_least", None)):
            if getattr(args, key) is None:
                value = saved.get(key, default)
                if value is not None and type(value) not in (int, float):
                    raise ValueError("invalid selection setting")
                if value is None and default is not None:
                    raise ValueError("invalid selection setting")
                setattr(args, key, value)
    if not math.isfinite(args.frame_ms) or args.frame_ms <= 0:
        raise ValueError("--frame-ms must be a positive finite number")
    if args.cpu_at_least is not None and not 0 <= args.cpu_at_least <= 100:
        raise ValueError("--cpu-at-least must be in 0..100")
    if not all(math.isfinite(x) and 0 <= x < 2**53 / 1e6 for x in (args.before, args.after)):
        raise ValueError("invalid review window")
    return dict(frame_ms=args.frame_ms, cpu=args.cpu_at_least, before=args.before, after=args.after)


def _human(data):
    print(f"Time base: {data['timebase']}   |   {data['events']} candidates   |   "
          f"{len(data['windows'])} windows   |   {data['review_s']:.3f} s")
    for i, win in enumerate(data["windows"], 1):
        kinds = ", ".join(sorted({e["kind"] for e in win["events"]}))
        sources = [f"{k} #{v['first_record']}-{v['last_record']}" for k, v in win["context"].items()]
        flag = " [extrapolated]" if win.get("extrapolated") else ""
        print(f"W{i}  {win['start_s']:.3f} - {win['end_s']:.3f} s{flag}  {kinds}")
        if sources:
            print("    " + ", ".join(sources))
        gaps = [e for e in win["events"] if e["kind"] == "report_gap"]
        if gaps:
            longest = max(gaps, key=lambda e: e["host_interval_us"])
            print(f"    {len(gaps)} report discontinuities. Longest host interval "
                  f"{longest['host_interval_us'] / 1000:g} ms ending at input.csv #{longest['record']}")
    if not data["events"]:
        print("No selected events. Check stream coverage before drawing conclusions.")
    if data.get("unlinked_frames"):
        print(f"{len(data['unlinked_frames'])} frame candidates have no reliable time link. "
              "Use --json for raw record numbers.")
    if data["warnings"]:
        print("Check: " + ", ".join(data["warnings"]))


def _run(args):
    if args.command == "doctor":
        result = inspect(args.collect or COLLECTORS, vars(args))
        return result, 0 if not args.collect or all(s["available"] for s in result.values()) else 1
    if args.command in ("record", "review"):
        from core.review import report
        selection_options = _review(args)
        if args.command == "review":
            data = report(args.run, **selection_options)
            if not args.json:
                _human(data)
                return None, 0
            return data, 0
        result = record(args.out, args.collect, vars(args),
                        on_ready=lambda: print("Ready: measurement started", file=sys.stderr, flush=True))
        summary = {k: result[k] for k in ("state", "measurement", "collectors", "warnings")}
        for key in ("error", "not_ready"):
            if key in result:
                summary[key] = result[key]
        if "end_us" in result["measurement"]:
            try:
                data = report(args.out, **selection_options)
                write_new(args.out / "review.json", data)
                summary["review"] = {"timebase": data["timebase"], "windows": len(data["windows"]),
                                     "events": data["events"], "review_s": data["review_s"],
                                     "warnings": data["warnings"]}
            except (ValueError, csv.Error, OSError) as exc:
                summary["review_error"] = type(exc).__name__
                return summary, 1
        return summary, 0 if result["state"] == "complete" else 1
    if args.command == "controller":
        from core.controller import review_controller
        return review_controller(args.run, args.window_ms, args.sample_rate), 0
    if args.command == "import-frames":
        from collectors.frames import normalize
        return normalize(args.source, args.out, pid=args.pid, qpc0=args.qpc0, qpc_hz=args.qpc_hz), 0
    from collectors.procmon import normalize
    result = normalize(args.source, args.out, pid=args.pid, anchor_record=args.anchor_record,
                       anchor_us=args.anchor_us, check_record=args.check_record, check_us=args.check_us,
                       time_col=args.time_col, tolerance_ms=args.tolerance_ms)
    return result, 0 if result["samples"] else 1


def main(argv=None):
    cli = parser()
    try:
        output, code = _run(cli.parse_args(argv))
    except (ValueError, csv.Error, OverflowError) as exc:
        cli.error(str(exc))
    except FileExistsError:
        cli.error("destination already exists. Choose a new output path.")
    except OSError as exc:
        cli.error(f"local file or service unavailable ({type(exc).__name__})")
    if output is not None:
        print(json.dumps(output, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
