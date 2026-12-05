"""Delta Lake deletion vectors: descriptor parsing, Z85 codec and bitmap reading with integrity checks.

Spec: https://github.com/delta-io/delta/blob/master/PROTOCOL.md#deletion-vector-descriptor-schema
A deletion vector marks row indexes of one data file as deleted. It is stored inline in the log (``i``), in a
``deletion_vector_<uuid>.bin`` file relative to the table (``u``) or at an absolute path (``p``).
File layout: a one-byte format version, then at ``offset``: size (4 bytes, big endian), the serialized bitmap
(``size`` bytes, starting with the little-endian magic 1681511377) and a CRC-32 of the bitmap (4 bytes, big endian).
"""

from __future__ import annotations

import struct
import uuid
import zlib
from dataclasses import asdict, dataclass
from typing import Any

from otflens.errors import MalformedFile, UnsupportedFeature
from otflens.readers.roaring import DV_MAGIC, decode_roaring64, encode_roaring64
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import join_uri

Z85_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-:+=^!/*?&<>()[]{}@%$#"
_Z85_INDEX = {c: i for i, c in enumerate(Z85_ALPHABET)}
UUID_Z85_LENGTH = 20
MAX_DECODE_CARDINALITY = 5_000_000
FILE_FORMAT_VERSION = 1


def z85_decode(text: str) -> bytes:
    """Decode Z85 text; its length must be a multiple of five characters."""
    if len(text) % 5:
        raise MalformedFile("Z85 text length is not a multiple of 5")
    out = bytearray()
    for i in range(0, len(text), 5):
        value = 0
        for ch in text[i: i + 5]:
            digit = _Z85_INDEX.get(ch)
            if digit is None:
                raise MalformedFile(f"Invalid Z85 character {ch!r}")
            value = value * 85 + digit
        if value > 0xFFFFFFFF:
            raise MalformedFile("Z85 group overflows 32 bits")
        out += value.to_bytes(4, "big")
    return bytes(out)


def z85_encode(data: bytes) -> str:
    if len(data) % 4:
        raise ValueError("Z85 input length must be a multiple of 4 bytes")
    out = []
    for i in range(0, len(data), 4):
        value = int.from_bytes(data[i: i + 4], "big")
        chars = []
        for _ in range(5):
            value, rem = divmod(value, 85)
            chars.append(Z85_ALPHABET[rem])
        out.append("".join(reversed(chars)))
    return "".join(out)


@dataclass(frozen=True)
class DeletionVectorDescriptor:
    storage_type: str
    path_or_inline: str
    offset: int | None
    size_in_bytes: int
    cardinality: int
    max_row_index: int | None = None

    @classmethod
    def from_action(cls, raw: Any) -> DeletionVectorDescriptor:
        if not isinstance(raw, dict):
            raise MalformedFile("Deletion vector descriptor is not an object")
        storage_type = raw.get("storageType")
        path = raw.get("pathOrInlineDv")
        size, card = raw.get("sizeInBytes"), raw.get("cardinality")
        if storage_type not in ("u", "i", "p"):
            raise UnsupportedFeature(f"Unknown deletion vector storage type {storage_type!r}")
        if not isinstance(path, str) or not path:
            raise MalformedFile("Deletion vector descriptor has no path or inline data")
        for name, value in (("sizeInBytes", size), ("cardinality", card)):
            if type(value) is not int or value < 0:
                raise MalformedFile(f"Deletion vector {name} is missing or invalid")
        offset = raw.get("offset")
        if offset is not None and (type(offset) is not int or offset < 0):
            raise MalformedFile("Deletion vector offset is invalid")
        max_index = raw.get("maxRowIndex")
        if max_index is not None and (type(max_index) is not int or max_index < 0):
            raise MalformedFile("Deletion vector maxRowIndex is invalid")
        return cls(storage_type, path, offset, int(size or 0), int(card or 0), max_index)

    @property
    def is_inline(self) -> bool:
        return self.storage_type == "i"

    def resolve_path(self, table_root: str) -> str | None:
        """Absolute location of the bitmap file, or None for inline vectors."""
        if self.storage_type == "i":
            return None
        if self.storage_type == "p":
            return self.path_or_inline
        if len(self.path_or_inline) < UUID_Z85_LENGTH:
            raise MalformedFile("Relative deletion vector path is too short to contain a UUID")
        prefix = self.path_or_inline[:-UUID_Z85_LENGTH]
        raw_uuid = z85_decode(self.path_or_inline[-UUID_Z85_LENGTH:])
        name = f"deletion_vector_{uuid.UUID(bytes=raw_uuid)}.bin"
        return join_uri(table_root, prefix, name) if prefix else join_uri(table_root, name)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DecodedDeletionVector:
    cardinality: int
    max_position: int | None
    ranges: list[tuple[int, int]]
    crc_valid: bool | None  # None: inline vectors carry no checksum
    size_valid: bool
    cardinality_matches: bool
    max_row_index_matches: bool | None

    @property
    def healthy(self) -> bool:
        return self.crc_valid is not False and self.size_valid and self.cardinality_matches and self.max_row_index_matches is not False


def encode_bitmap_payload(positions: list[int]) -> bytes:
    return DV_MAGIC + encode_roaring64(positions)


def encode_file_blob(positions: list[int]) -> bytes:
    """Bytes stored at a deletion vector file offset (size + bitmap + checksum). Used by tests and fixtures."""
    payload = encode_bitmap_payload(positions)
    return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def encode_file(positions: list[int]) -> tuple[bytes, int, int]:
    """A complete one-vector deletion vector file: (content, offset, sizeInBytes)."""
    blob = encode_file_blob(positions)
    return bytes([FILE_FORMAT_VERSION]) + blob, 1, len(blob) - 8


def _summarize(positions: list[int], descriptor: DeletionVectorDescriptor, *, crc_valid: bool | None, size_valid: bool, max_ranges: int) -> DecodedDeletionVector:
    positions.sort()
    ranges: list[tuple[int, int]] = []
    for p in positions:
        if ranges and p == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], p)
        elif len(ranges) < max_ranges:
            ranges.append((p, p))
    max_position = positions[-1] if positions else None
    return DecodedDeletionVector(
        cardinality=len(positions), max_position=max_position, ranges=ranges, crc_valid=crc_valid, size_valid=size_valid,
        cardinality_matches=len(positions) == descriptor.cardinality,
        max_row_index_matches=None if descriptor.max_row_index is None else (max_position or 0) <= descriptor.max_row_index,
    )


def _positions_from_payload(payload: bytes) -> list[int]:
    if payload[:4] != DV_MAGIC:
        raise UnsupportedFeature("Deletion vector does not start with the expected magic number", hint="Unsupported bitmap serialization.")
    return decode_roaring64(payload[4:])


def read_deletion_vector(descriptor: DeletionVectorDescriptor, table_root: str, storage: AuthorizedStorage | None, *,
                         max_ranges: int = 1000) -> DecodedDeletionVector:
    """Decode and verify a deletion vector. Raises ``MalformedFile``/``UnsupportedFeature`` for broken or unsupported vectors."""
    if descriptor.cardinality > MAX_DECODE_CARDINALITY:
        raise UnsupportedFeature(
            f"Deletion vector holds {descriptor.cardinality} rows, above the {MAX_DECODE_CARDINALITY} decode limit",
            hint="The descriptor's cardinality is still reported, but the bitmap is not expanded.")
    if descriptor.is_inline:
        payload = z85_decode(descriptor.path_or_inline)[: descriptor.size_in_bytes]
        positions = _positions_from_payload(payload)
        return _summarize(positions, descriptor, crc_valid=None, size_valid=len(payload) == descriptor.size_in_bytes, max_ranges=max_ranges)
    if storage is None:
        raise UnsupportedFeature("Storage access is required to read this deletion vector")
    path = descriptor.resolve_path(table_root)
    assert path is not None
    if descriptor.offset is None:
        raise MalformedFile("File-backed deletion vector has no offset")
    blob = storage.read_range(path, descriptor.offset, descriptor.size_in_bytes + 8)
    if len(blob) < 8:
        raise MalformedFile("Deletion vector file is shorter than its size and checksum fields")
    (declared,) = struct.unpack_from(">I", blob, 0)
    payload = blob[4: 4 + declared]
    size_valid = declared == descriptor.size_in_bytes and len(payload) == declared
    if not size_valid or len(blob) < 8 + declared:
        raise MalformedFile(f"Deletion vector size mismatch: descriptor {descriptor.size_in_bytes}, file {declared}",
                            hint="The descriptor offset or size does not match the bitmap file.")
    (expected,) = struct.unpack_from(">I", blob, 4 + declared)
    crc_valid = expected == (zlib.crc32(payload) & 0xFFFFFFFF)
    positions = _positions_from_payload(payload)
    return _summarize(positions, descriptor, crc_valid=crc_valid, size_valid=True, max_ranges=max_ranges)
