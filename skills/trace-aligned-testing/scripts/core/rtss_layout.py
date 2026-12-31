"""Interpret a narrow, numeric subset of OverlayEditor. Never evaluate formulas."""

from __future__ import annotations

import configparser
from dataclasses import dataclass
import re

# Key by HAL identity, never the user-visible label or a particular layer order.
_IDS = {
    "cpu usage": ("cpu_load_percent", "%"),
    "cpu# usage": ("cpu_thread_load_percent", "%"),
    "cpu temperature": ("cpu_temp_c", "C"),
    "cpu power": ("cpu_power_w", "W"),
    "cpu clock": ("cpu_clock_mhz", "MHz"),
    "ram usage": ("ram_mb", "MB"),
    "ram usage percent": ("ram_percent", "%"),
    "gpu# usage": ("gpu_load_percent", "%"),
    "gpu# temperature": ("gpu_temp_c", "C"),
    "gpu# memory temperature": ("gpu_memory_temp_c", "C"),
    "gpu# clock": ("gpu_clock_mhz", "MHz"),
    "gpu# memory clock": ("gpu_memory_clock_mhz", "MHz"),
    "gpu# fan tachometer": ("gpu_fan_rpm", "RPM"),
    "gpu# power": ("gpu_power_w", "W"),
    "gpu# memory usage": ("gpu_memory_mb", "MB"),
    "gpu# memory usage percent": ("gpu_memory_percent", "%"),
}
_LAYER = re.compile(r"<L([0-9]{1,5})>")
_MACRO = re.compile(r"%([^%<>\r\n]+)%")
_TAG = re.compile(r"<[^<>\r\n]*>")
_ALIGN = re.compile(r"<A(?:-?[0-9]+|=[^<>]+)>")
_NUMBER = re.compile(r"[+-]?[0-9]{1,12}(?:[.,][0-9]{1,8})?")


def settings(raw):
    """Use byte-preserving text for ANSI layouts and the matching OSD strings."""
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=True)
    try:
        parser.read_string(raw.removeprefix(b"\xef\xbb\xbf").decode("latin1"))
    except configparser.Error:
        raise ValueError("Invalid RTSS settings") from None
    if parser.defaults():
        raise ValueError("Unsupported RTSS settings defaults")
    return parser


def _count(section, name, limit=1024):
    raw = section.get(name, "0")
    if not re.fullmatch(r"[0-9]{1,5}", raw) or int(raw) > limit:
        raise ValueError("Invalid RTSS layout count")
    return int(raw)


def _plain(text):
    return _TAG.sub("", text).replace("\b", "").strip()


def _unit(text):
    return text.strip().removeprefix("Â°").removeprefix("°").casefold()


@dataclass(frozen=True)
class Sensor:
    gpu: int | None
    slot: int
    metric: str
    unit: str
    factor: int

    def row(self, raw):
        value = None
        if _NUMBER.fullmatch(raw):
            value = float(raw.replace(",", ".")) * self.factor
            if self.unit == "%" and not 0 <= value <= 100:
                value = None
        return self.gpu, self.slot, self.metric, self.unit, value


def _sensor(item, slot):
    if item.get("provider", "").lower() != "hal":
        return None
    key = item.get("id", "").lower()
    match = re.fullmatch(r"(gpu|cpu)([1-9][0-9]{0,3}) (.+)", key)
    gpu = None
    if match:
        device, ordinal, label = match.groups()
        key = device + "# " + label
        if device == "gpu":
            gpu = int(ordinal) - 1
    elif "#" in key:
        return None
    if key not in _IDS:
        return None
    metric, unit = _IDS[key]
    formula = "".join(item.get("formula", "").lower().split())
    shown = _unit(item.get("units", ""))
    if unit == "MB" and shown == "gb" and formula == "x/1024":
        factor = 1024
    elif shown == unit.lower() and formula in ("", "x"):
        factor = 1
    else:
        return None
    if not re.fullmatch(r"(?:%[-+ 0]*[0-9]{0,2}(?:\.[0-9])?[fdi])?", item.get("format", "")):
        return None
    return Sensor(gpu, slot, metric, unit, factor)


def _table_rows(table, sources):
    # Both alignment tags give every cell its own value and unit, even when
    # a sensor is missing. Without delimiters never guess a column by position.
    if not all(table.get(k, "0") != "0" for k in ("valuealignment", "unitsalignment")):
        return []
    rows = []
    for line in range(_count(table, "lines", 64)):
        key = f"line{line}"
        rows.append([sources.get(table.get(f"{key}cell{i}source", "").lower())
                     for i in range(_count(table, key + "cells", 64))])
    return rows


def _read_table(raw, rows):
    lines = raw.rstrip("\r\n").split("\n")
    if len(lines) != len(rows):
        raise ValueError("RTSS table row count changed")
    for line, sensors in zip(lines, rows):
        cells = _ALIGN.split(line.partition("\t")[2])[1:]
        if len(cells) != 2 * len(sensors):
            raise ValueError("RTSS table cell alignment changed")
        for i, sensor in enumerate(sensors):
            if sensor is not None:
                value, unit = map(_plain, cells[2*i:2*i+2])
                expected = "gb" if sensor.factor == 1024 else sensor.unit.lower()
                if value and _unit(unit) != expected:
                    raise ValueError("RTSS table unit changed")
                yield sensor.row(value)


class Layout:
    """Compile the active .ovl once. Emit only stable IDs and checked numbers."""

    def __init__(self, raw):
        cfg = settings(raw)
        general = cfg["General"] if "General" in cfg else {}
        sources = {}
        for i in range(_count(general, "sources")):
            key = f"Source{i}"
            if key in cfg:
                item = cfg[key]
                name = item.get("name", "").lower()
                if name:
                    # Duplicate aliases can select another provider at runtime.
                    sources[name] = None if name in sources else _sensor(item, i)
        tables = {}
        for i in range(_count(general, "tables", 64)):
            key = f"Table{i}"
            if key in cfg:
                item = cfg[key]
                name = item.get("name", "").lower()
                tables[name] = [] if name in tables else _table_rows(item, sources)

        self.count = _count(general, "layers")
        self.fields, self.tables = {}, {}
        for i in range(self.count):
            key = f"Layer{i}"
            if key not in cfg:
                raise ValueError("Incomplete RTSS layout")
            text = cfg[key].get("text", "").strip('"')
            table = re.fullmatch(r"<TT=([^<>]+)>", text)
            if table:
                rows = tables.get(table[1].lower(), [])
                if any(any(row) for row in rows):
                    self.tables[i] = rows
                continue
            # Accept direct macros plus presentation tags. Never infer a value
            # from a chart, conditional, expression, or a second placeholder.
            text = re.sub(r"<[CSAD](?:=[^<>]*|[0-9]*)>", "", text)
            matches = list(_MACRO.finditer(text))
            if "<" in text or len(matches) != 1:
                continue
            token = matches[0]
            sensor = sources.get(token[1].lower())
            if sensor:
                self.fields[i] = (sensor, text[:token.start()].strip(), text[token.end():].strip())
        if not self.fields and not self.tables:
            raise ValueError("No supported HAL fields. Use an OverlayEditor layout such as mini.ovl")

    def decode(self, payload):
        text = payload.decode("latin1")
        parts = _LAYER.split(text)
        if len(parts) != 1 + 2 * self.count or any(int(k) != i for i, k in enumerate(parts[1::2])):
            raise ValueError("RTSS live layers differ from the saved layout")
        readings = {}
        for i, (sensor, prefix, suffix) in self.fields.items():
            field = _plain(parts[2*i+2])
            if field and (not field.startswith(prefix) or not field.endswith(suffix)):
                raise ValueError("RTSS field differs from the saved layout")
            raw = field.removeprefix(prefix).removesuffix(suffix).strip()
            readings.setdefault(sensor.slot, sensor.row(raw))
        for i, rows in self.tables.items():
            for row in _read_table(parts[2*i+2], rows):
                readings.setdefault(row[1], row)
        return [readings[k] for k in sorted(readings)]
