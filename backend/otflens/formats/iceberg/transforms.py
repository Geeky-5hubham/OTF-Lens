"""Iceberg partition transforms used for read-only partition-pruning projections (spec: Partition Transforms)."""

from __future__ import annotations

import struct
from datetime import date, datetime
from typing import Any

EPOCH = date(1970, 1, 1)


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (32 - r))) & 0xFFFFFFFF


def murmur3_32(data: bytes, seed: int = 0) -> int:
    c1, c2 = 0xCC9E2D51, 0x1B873593
    h = seed
    n = len(data) // 4
    for i in range(n):
        (k,) = struct.unpack_from("<I", data, i * 4)
        k = (k * c1) & 0xFFFFFFFF
        k = _rotl(k, 15)
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
        h = _rotl(h, 13)
        h = (h * 5 + 0xE6546B64) & 0xFFFFFFFF
    tail = data[n * 4:]
    k = 0
    for i in range(len(tail) - 1, -1, -1):
        k = (k << 8) | tail[i]
    if tail:
        k = (k * c1) & 0xFFFFFFFF
        k = _rotl(k, 15)
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def _hash_value(value: Any, type_str: str) -> int | None:
    bt = type_str.split("(")[0]
    if bt in ("int", "long", "date", "time", "timestamp", "timestamptz"):
        if bt == "date" and isinstance(value, str):
            value = (date.fromisoformat(value) - EPOCH).days
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                return None
        return murmur3_32(struct.pack("<q", int(value)))
    if bt == "string":
        return murmur3_32(str(value).encode("utf-8"))
    return None  # decimals/uuid/binary not projected


def bucket(value: Any, type_str: str, n: int) -> int | None:
    h = _hash_value(value, type_str)
    return None if h is None else (h & 0x7FFFFFFF) % n


def temporal(value: Any, transform: str) -> int | None:
    """year/month/day/hour of a date/timestamp value (ISO string, date, datetime or already-an-int day count)."""
    try:
        if isinstance(value, int | float):
            return int(value)
        s = str(value)
        if "T" in s or " " in s:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00").split("+")[0] if "+" in s[10:] else s.replace("Z", ""))
        else:
            dt = datetime.combine(date.fromisoformat(s), datetime.min.time())
    except ValueError:
        return None
    if transform == "year":
        return dt.year - 1970
    if transform == "month":
        return (dt.year - 1970) * 12 + dt.month - 1
    if transform == "day":
        return (dt.date() - EPOCH).days
    if transform == "hour":
        return (dt.date() - EPOCH).days * 24 + dt.hour
    return None


def partition_value_as_int(value: Any, transform: str) -> int | None:
    """Stored partition values may be ints or ISO strings (logical date types)."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        if transform == "day":
            try:
                return (date.fromisoformat(value) - EPOCH).days
            except ValueError:
                return None
        try:
            return int(value)
        except ValueError:
            return None
    return None


def truncate(value: Any, width: int, type_str: str) -> Any:
    bt = type_str.split("(")[0]
    if bt in ("int", "long"):
        v = int(value)
        return v - (v % width)
    if bt == "string":
        return str(value)[:width]
    return None
