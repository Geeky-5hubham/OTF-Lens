"""Iceberg type helpers: JSON type -> display string, single-value binary decoding (spec Appendix D)."""

from __future__ import annotations

import struct
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

PRIMITIVES = {
    "boolean", "int", "long", "float", "double", "date", "time", "timestamp", "timestamptz",
    "timestamp_ns", "timestamptz_ns", "string", "uuid", "binary", "variant", "unknown",
}


def type_to_str(t: Any) -> str:
    if isinstance(t, str):
        return t
    if isinstance(t, dict):
        kind = t.get("type")
        if kind == "struct":
            return "struct<" + ", ".join(f"{f['name']}: {type_to_str(f['type'])}" for f in t.get("fields", [])) + ">"
        if kind == "list":
            return f"list<{type_to_str(t['element'])}>"
        if kind == "map":
            return f"map<{type_to_str(t['key'])}, {type_to_str(t['value'])}>"
    return str(t)


def is_nested(t: Any) -> bool:
    return isinstance(t, dict) and t.get("type") in ("struct", "list", "map")


def base_type(t: str) -> str:
    return t.split("(", 1)[0].split("[", 1)[0].split("<", 1)[0]


def decode_bound(type_str: str, raw: bytes | None) -> Any:
    """Decode a lower/upper bound. Returns a JSON-safe value or a hex string when undecodable."""
    if raw is None:
        return None
    try:
        bt = base_type(type_str)
        if bt == "boolean":
            return raw[0] != 0
        if bt in ("int",):
            return struct.unpack("<i", raw)[0]
        if bt == "date":
            return (date(1970, 1, 1) + timedelta(days=struct.unpack("<i", raw)[0])).isoformat()
        if bt == "long":
            return struct.unpack("<q", raw)[0]
        if bt == "time":
            us = struct.unpack("<q", raw)[0]
            s, micro = divmod(us, 1_000_000)
            return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}.{micro:06d}"
        if bt in ("timestamp", "timestamptz"):
            us = struct.unpack("<q", raw)[0]
            return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=us)).isoformat()
        if bt in ("timestamp_ns", "timestamptz_ns"):
            ns = struct.unpack("<q", raw)[0]
            return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=ns // 1000)).isoformat() + f"+{ns % 1000}ns"
        if bt == "float":
            return struct.unpack("<f", raw)[0]
        if bt == "double":
            return struct.unpack("<d", raw)[0]
        if bt == "string":
            return raw.decode("utf-8")
        if bt == "uuid":
            return str(uuid.UUID(bytes=raw))
        if bt == "decimal":
            scale = int(type_str.split(",")[1].rstrip(") "))
            return str(Decimal(int.from_bytes(raw, "big", signed=True)).scaleb(-scale))
        if bt in ("fixed", "binary"):
            return raw.hex()
    except (struct.error, UnicodeDecodeError, ValueError, IndexError):
        pass
    return "0x" + raw.hex()


def comparable(type_str: str, value: Any) -> Any:
    """Normalise python/text values for bound comparisons. Returns None when not comparable."""
    bt = base_type(type_str)
    try:
        if bt in ("int", "long"):
            return int(value)
        if bt in ("float", "double"):
            return float(value)
        if bt == "decimal":
            return Decimal(str(value))
        if bt in ("string", "date", "time", "timestamp", "timestamptz", "timestamp_ns", "timestamptz_ns", "uuid"):
            return str(value)
        if bt == "boolean":
            return str(value).lower() in ("true", "1")
    except (ValueError, ArithmeticError):
        return None
    return None
