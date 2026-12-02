"""Puffin file reader (footer + blob metadata) and writer used by fixtures."""

from __future__ import annotations

import json
import struct
from typing import Any

from otflens.errors import MalformedFile, UnsupportedFeature
from otflens.plugins.base import FileReaderPlugin
from otflens.readers.roaring import decode_deletion_vector
from otflens.storage.base import AuthorizedStorage

PUFFIN_MAGIC = b"PFA1"
FLAG_FOOTER_COMPRESSED = 1


def write_puffin(blobs: list[tuple[dict[str, Any], bytes]], properties: dict[str, str] | None = None) -> tuple[bytes, list[dict[str, Any]]]:
    """Return (file bytes, blob metadata with offsets). Each blob: (metadata without offset/length, payload)."""
    out = bytearray(PUFFIN_MAGIC)
    metas = []
    for meta, payload in blobs:
        m = dict(meta)
        m["offset"] = len(out)
        m["length"] = len(payload)
        out += payload
        metas.append(m)
    out += PUFFIN_MAGIC
    footer = json.dumps({"blobs": metas, "properties": properties or {}}).encode()
    out += footer + struct.pack("<I", len(footer)) + struct.pack("<I", 0) + PUFFIN_MAGIC
    return bytes(out), metas


class PuffinReader(FileReaderPlugin):
    name = "puffin"
    extensions = (".puffin", ".stats")

    def inspect(self, storage: AuthorizedStorage, path: str, **options: Any) -> dict[str, Any]:
        info = storage.stat(path)
        if info is None:
            raise MalformedFile(f"Puffin file not found: {path}")
        size = info.size
        if size < 4 + 4 + 12:
            raise MalformedFile("File is too small to be a Puffin file")
        head = storage.read_range(path, 0, 4)
        if head != PUFFIN_MAGIC:
            raise MalformedFile("Missing Puffin header magic 'PFA1'", hint="The file is not a Puffin file or is corrupted.")
        tail = storage.read_range(path, size - 12, 12)
        payload_size, flags = struct.unpack("<II", tail[:8])
        if tail[8:] != PUFFIN_MAGIC:
            raise MalformedFile("Missing Puffin footer magic 'PFA1'")
        if flags & FLAG_FOOTER_COMPRESSED:
            raise UnsupportedFeature(
                "Puffin footer payload is compressed", hint="Only uncompressed footers are decoded by this build (lz4/zstd footers are unsupported)."
            )
        if payload_size > 64 * 1024 * 1024 or payload_size > size:
            raise MalformedFile(f"Implausible footer size {payload_size}")
        footer_start = size - 12 - payload_size
        if footer_start < 8:
            raise MalformedFile("Footer overlaps the header")
        footer_magic = storage.read_range(path, footer_start - 4, 4)
        if footer_magic != PUFFIN_MAGIC:
            raise MalformedFile("Missing Puffin magic before footer payload")
        try:
            footer = json.loads(storage.read_range(path, footer_start, payload_size))
        except json.JSONDecodeError as exc:
            raise MalformedFile("Footer payload is not valid JSON", hint=str(exc)) from exc
        blobs = []
        for b in footer.get("blobs", []):
            entry = {
                "type": b.get("type"), "fields": b.get("fields", []), "snapshot_id": b.get("snapshot-id"),
                "sequence_number": b.get("sequence-number"), "offset": b.get("offset"), "length": b.get("length"),
                "compression_codec": b.get("compression-codec"), "properties": b.get("properties", {}),
            }
            off, ln = entry["offset"], entry["length"]
            if off is None or ln is None or off < 4 or off + ln > footer_start - 4:
                entry["error"] = "blob offset/length outside file body"
            blobs.append(entry)
        return {"path": path, "size": size, "header_magic": "PFA1", "footer_payload_size": payload_size, "flags": flags,
                "properties": footer.get("properties", {}), "blobs": blobs, "blob_count": len(blobs)}

    def read_blob(self, storage: AuthorizedStorage, path: str, offset: int, length: int) -> bytes:
        return storage.read_range(path, offset, length)

    def decode_dv(self, storage: AuthorizedStorage, path: str, offset: int, length: int) -> dict[str, Any]:
        blob = self.read_blob(storage, path, offset, length)
        dv = decode_deletion_vector(blob)
        return {
            "encoding": "deletion-vector-v1", "cardinality": dv.cardinality, "max_position": dv.max_position,
            "ranges": [[a, b] for a, b in dv.ranges], "crc32_valid": dv.crc_valid, "crc32_expected": dv.crc_expected,
            "crc32_actual": dv.crc_actual, "declared_length": dv.declared_length,
        }
