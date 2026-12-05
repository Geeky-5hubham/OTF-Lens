"""Delta Lake fixtures: tables written by a real Delta writer (delta-rs) plus hand-crafted deletion-vector commits.

delta-rs cannot write deletion vectors, so those commits are appended to the log directly. delta-rs's own reader is used in tests to
confirm that the crafted vectors mean what OTF Lens decodes.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa

from otflens.readers.delta_dv import encode_bitmap_payload, encode_file, z85_encode


@dataclass
class DeltaFixture:
    path: Path
    uri: str


def rows(start: int, n: int, region: str) -> pa.Table:
    return pa.table({
        "id": pa.array(range(start, start + n), pa.int64()),
        "region": pa.array([region] * n),
        "amount": pa.array([float(i) * 1.5 for i in range(n)]),
        "status": pa.array(["NEW"] * n),
    })


def latest_log_version(table: Path) -> int:
    return max(int(p.name[:20]) for p in (table / "_delta_log").glob("*.json"))


def current_adds(table: Path) -> dict[str, dict]:
    """Replay the JSON log and return the raw add action of every active file."""
    live: dict[str, dict] = {}
    for p in sorted((table / "_delta_log").glob("*.json")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            action = json.loads(line)
            if "add" in action:
                live[action["add"]["path"]] = action["add"]
            if "remove" in action:
                live.pop(action["remove"]["path"], None)
    return live


def add_deletion_vector(table: Path, file_path: str, positions: list[int], *, inline: bool = False, timestamp_ms: int | None = None,
                        corrupt_crc: bool = False, drop_file: bool = False) -> int:
    """Append a DELETE commit that attaches a deletion vector to ``file_path``. Returns the new version."""
    add = current_adds(table)[file_path]
    ts = timestamp_ms or int(time.time() * 1000)
    if inline:
        raw = encode_bitmap_payload(positions)
        padded = raw + b"\x00" * (-len(raw) % 4)
        descriptor = {"storageType": "i", "pathOrInlineDv": z85_encode(padded), "sizeInBytes": len(raw), "cardinality": len(positions)}
    else:
        content, offset, size = encode_file(positions)
        if corrupt_crc:
            content = content[:-1] + bytes([content[-1] ^ 0xFF])
        name = uuid.uuid4()
        (table / f"deletion_vector_{name}.bin").write_bytes(content)
        descriptor = {"storageType": "u", "pathOrInlineDv": z85_encode(name.bytes), "offset": offset, "sizeInBytes": size, "cardinality": len(positions)}
        if drop_file:
            (table / f"deletion_vector_{name}.bin").unlink()
    remove = {k: add[k] for k in ("path", "partitionValues", "size") if k in add}
    remove.update(dataChange=True, deletionTimestamp=ts)
    version = latest_log_version(table) + 1
    actions = [{"commitInfo": {"timestamp": ts, "operation": "DELETE", "operationParameters": {"predicate": "[\"id < 3\"]"}, "engineInfo": "otflens-test"}},
               {"remove": remove}, {"add": {**add, "deletionVector": descriptor, "dataChange": True, "modificationTime": ts}}]
    (table / "_delta_log" / f"{version:020d}.json").write_text("\n".join(json.dumps(a) for a in actions), encoding="utf-8")
    return version


def build_delta_table(root: Path, name: str = "events", *, checkpoint: bool = True, small_appends: int = 3, dv: bool = True,
                      column_mapping: bool = False) -> DeltaFixture:
    """Partitioned table with several small appends, a DELETE (rewrite), an optional checkpoint and optional deletion vectors."""
    from deltalake import DeltaTable, write_deltalake

    from otflens.storage.paths import local_to_uri

    table = root / name
    config = {"delta.enableDeletionVectors": "true"} if dv else {}
    if column_mapping:
        config["delta.columnMapping.mode"] = "name"
    write_deltalake(str(table), pa.concat_tables([rows(0, 50, "EU"), rows(50, 50, "US")]), partition_by=["region"], configuration=config or None)
    for i in range(small_appends):
        write_deltalake(str(table), rows(1000 + i * 10, 5, "EU" if i % 2 == 0 else "AP"), mode="append")
    DeltaTable(str(table)).delete("id < 5")
    if checkpoint:
        DeltaTable(str(table)).create_checkpoint()
    if dv:
        adds = current_adds(table)
        eu = next(p for p, a in adds.items() if a["partitionValues"].get("region") == "EU" and a["size"] == max(x["size"] for x in adds.values() if x["partitionValues"].get("region") == "EU"))
        us = next(p for p, a in adds.items() if a["partitionValues"].get("region") == "US")
        add_deletion_vector(table, eu, [0, 1, 2])
        add_deletion_vector(table, us, [5, 6], inline=True)
    return DeltaFixture(table, local_to_uri(str(table)))
