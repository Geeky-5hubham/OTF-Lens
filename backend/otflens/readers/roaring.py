"""Portable Roaring bitmap + Iceberg V3 deletion-vector (deletion-vector-v1) codec.

Spec: https://iceberg.apache.org/puffin-spec/#deletion-vector-v1-blob-type
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

from otflens.errors import MalformedFile, UnsupportedFeature

SERIAL_COOKIE_NO_RUN = 12346
SERIAL_COOKIE = 12347
NO_OFFSET_THRESHOLD = 4
DV_MAGIC = bytes([0xD1, 0xD3, 0x39, 0x64])
ARRAY_MAX = 4096


def _decode_roaring32(buf: memoryview, pos: int) -> tuple[list[int], int]:
    """Decode one 32-bit portable roaring bitmap at ``pos``. Returns (values, new_pos)."""
    try:
        (cookie,) = struct.unpack_from("<I", buf, pos)
        has_runs = (cookie & 0xFFFF) == SERIAL_COOKIE
        if has_runs:
            size = (cookie >> 16) + 1
            pos += 4
            run_bytes = (size + 7) // 8
            run_flags = bytes(buf[pos: pos + run_bytes])
            pos += run_bytes
        elif cookie == SERIAL_COOKIE_NO_RUN:
            (size,) = struct.unpack_from("<I", buf, pos + 4)
            pos += 8
            run_flags = b""
        else:
            raise MalformedFile(f"Invalid roaring cookie {cookie:#x}")
        if size > 65536:
            raise MalformedFile("Roaring bitmap declares more than 65536 containers")
        keys, cards = [], []
        for _ in range(size):
            k, c = struct.unpack_from("<HH", buf, pos)
            pos += 4
            keys.append(k)
            cards.append(c + 1)
        if not has_runs or size >= NO_OFFSET_THRESHOLD:
            pos += 4 * size  # offsets are redundant for sequential decoding
        values: list[int] = []
        for i in range(size):
            high = keys[i] << 16
            is_run = has_runs and (run_flags[i // 8] >> (i % 8)) & 1
            if is_run:
                (n_runs,) = struct.unpack_from("<H", buf, pos)
                pos += 2
                for _ in range(n_runs):
                    start, length = struct.unpack_from("<HH", buf, pos)
                    pos += 4
                    values.extend(high | v for v in range(start, start + length + 1))
            elif cards[i] > ARRAY_MAX:
                bits = int.from_bytes(bytes(buf[pos: pos + 8192]), "little")
                pos += 8192
                values.extend(high | b for b in range(65536) if (bits >> b) & 1)
            else:
                arr = struct.unpack_from(f"<{cards[i]}H", buf, pos)
                pos += 2 * cards[i]
                values.extend(high | v for v in arr)
        return values, pos
    except struct.error as exc:
        raise MalformedFile("Roaring bitmap is truncated") from exc


def encode_roaring32(values: list[int]) -> bytes:
    by_key: dict[int, list[int]] = {}
    for v in sorted(set(values)):
        by_key.setdefault(v >> 16, []).append(v & 0xFFFF)
    keys = sorted(by_key)
    out = bytearray(struct.pack("<II", SERIAL_COOKIE_NO_RUN, len(keys)))
    for k in keys:
        out += struct.pack("<HH", k, len(by_key[k]) - 1)
    body = bytearray()
    offsets = []
    base = len(out) + 4 * len(keys)
    for k in keys:
        offsets.append(base + len(body))
        vals = by_key[k]
        if len(vals) > ARRAY_MAX:
            bits = 0
            for v in vals:
                bits |= 1 << v
            body += bits.to_bytes(8192, "little")
        else:
            body += struct.pack(f"<{len(vals)}H", *vals)
    out += b"".join(struct.pack("<I", o) for o in offsets)
    out += body
    return bytes(out)


def decode_roaring64(data: bytes) -> list[int]:
    """Decode the 64-bit portable format used by deletion vectors."""
    buf = memoryview(data)
    try:
        (n,) = struct.unpack_from("<Q", buf, 0)
    except struct.error as exc:
        raise MalformedFile("Bitmap is too short") from exc
    if n > 1 << 20:
        raise MalformedFile(f"Implausible bitmap count {n}")
    pos = 8
    out: list[int] = []
    for _ in range(n):
        try:
            (high,) = struct.unpack_from("<I", buf, pos)
        except struct.error as exc:
            raise MalformedFile("Bitmap is truncated") from exc
        pos += 4
        vals, pos = _decode_roaring32(buf, pos)
        out.extend((high << 32) | v for v in vals)
    return out


def encode_roaring64(values: list[int]) -> bytes:
    by_high: dict[int, list[int]] = {}
    for v in sorted(set(values)):
        by_high.setdefault(v >> 32, []).append(v & 0xFFFFFFFF)
    out = bytearray(struct.pack("<Q", len(by_high)))
    for h in sorted(by_high):
        out += struct.pack("<I", h) + encode_roaring32(by_high[h])
    return bytes(out)


@dataclass
class DeletionVector:
    cardinality: int
    max_position: int | None
    ranges: list[tuple[int, int]]  # inclusive contiguous ranges of deleted positions
    crc_valid: bool
    crc_expected: int
    crc_actual: int
    declared_length: int


def encode_deletion_vector(positions: list[int]) -> bytes:
    bitmap = encode_roaring64(positions)
    payload = DV_MAGIC + bitmap
    return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def decode_deletion_vector(blob: bytes, *, max_ranges: int = 5000) -> DeletionVector:
    if len(blob) < 12:
        raise MalformedFile("Deletion vector blob is shorter than the minimum 12 bytes")
    (length,) = struct.unpack_from(">I", blob, 0)
    if length + 8 != len(blob):
        raise MalformedFile(
            f"Deletion vector length field ({length}) does not match blob size ({len(blob)})",
            hint="The blob offsets in the manifest entry or Puffin footer may be wrong.",
        )
    payload = blob[4: 4 + length]
    if payload[:4] != DV_MAGIC:
        raise UnsupportedFeature("Blob does not start with the deletion-vector magic bytes", hint="Not a deletion-vector-v1 encoding.")
    (crc_expected,) = struct.unpack_from(">I", blob, 4 + length)
    crc_actual = zlib.crc32(payload) & 0xFFFFFFFF
    positions = decode_roaring64(payload[4:])
    positions.sort()
    ranges: list[tuple[int, int]] = []
    for p in positions:
        if ranges and p == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], p)
        elif len(ranges) < max_ranges:
            ranges.append((p, p))
    return DeletionVector(
        cardinality=len(positions), max_position=positions[-1] if positions else None, ranges=ranges,
        crc_valid=crc_expected == crc_actual, crc_expected=crc_expected, crc_actual=crc_actual, declared_length=length,
    )
