"""Classify timestamped log records without discarding undated evidence."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from compoundops.models.manifest import LogsSpec

_STAMP = re.compile(
    r"^\[?(?:[A-Z](\d{8})|(\d{4}[-/]\d\d[-/]\d\d))[T ]"
    r"(\d\d:\d\d:\d\d)(?:[.,](\d+))?(Z|[+-]\d\d:\d\d)?(?=\s|\]|$)"
)


def timestamp(line: str, offset: int | None) -> datetime | None:
    match = _STAMP.match(line)
    if not match:
        return None
    compact, date, clock, fraction, zone = match.groups()
    if compact:
        date = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
    if not zone and offset is None:
        return None
    fraction = ((fraction or "") + "000000")[:6]
    try:
        dt = datetime.fromisoformat(
            f"{date.replace('/', '-')}T{clock}.{fraction}{(zone or '').replace('Z', '+00:00')}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(minutes=offset)))
        return dt
    except ValueError:
        return None


_JAVA = re.compile(
    r"^(?:(?:Caused by:|Suppressed:)\s*)?(?:[\w$]+\.)+[\w$]*(?:Exception|Error)(?::|$)|^at \S+\("
)


def matching_lines(stream: str, pattern: re.Pattern, logs: LogsSpec) -> list[str]:
    """Inherit a timestamp only within a contiguous Java stack trace."""
    matches = []
    header = None
    for raw in stream.splitlines():
        line = raw.strip()
        if logs.window_seconds is not None:
            current = _STAMP.match(line)
            if current:
                header = current.group()
            elif header and _JAVA.match(line):
                line = f"{header} {line}"
            else:
                header = None
        if pattern.search(line):
            matches.append(line)
    return matches


def classify(lines: list[str], logs: LogsSpec, now: datetime) -> tuple[list[str], list[str], bool]:
    if logs.window_seconds is None:
        return lines, [], False
    active, historical = [], []
    uncertain = False
    for line in dict.fromkeys(lines):
        stamp = timestamp(line, logs.utc_offset_minutes)
        if stamp is None or stamp > now:
            uncertain = True
            active.append(line)
        elif (now - stamp).total_seconds() > logs.window_seconds:
            historical.append(line)
        else:
            active.append(line)
    return active, historical, uncertain
