from __future__ import annotations

import struct

import pytest
from conftest import build_v2_table, load_handle, storage_for

from otflens.errors import MalformedFile, PathNotAuthorized, SizeLimitExceeded, SsrfBlocked, ValidationFailed
from otflens.readers.delete_files import (
    inspect_deletion_vector,
    inspect_equality_deletes,
    inspect_position_deletes,
)
from otflens.readers.parquet import ParquetReader
from otflens.readers.puffin import PuffinReader, write_puffin
from otflens.readers.roaring import (
    decode_deletion_vector,
    decode_roaring64,
    encode_deletion_vector,
    encode_roaring64,
)
from otflens.secure import is_secret_ref, redact, resolve_secret_ref, validate_outbound_url
from otflens.storage.paths import authorize, normalize_uri, prefix_contains


# ------------------------------------------------------------------ roaring / deletion vectors
def test_roaring_roundtrip_array_and_bitmap_containers():
    positions = list(range(0, 100)) + [70_000, 70_001] + list(range(200_000, 205_000)) + [(1 << 32) + 7]
    assert sorted(decode_roaring64(encode_roaring64(positions))) == sorted(set(positions))


def test_deletion_vector_crc_and_length_validation():
    blob = encode_deletion_vector([1, 2, 3, 10])
    dv = decode_deletion_vector(blob)
    assert dv.cardinality == 4 and dv.crc_valid and dv.ranges == [(1, 3), (10, 10)] and dv.max_position == 10
    bad = bytearray(blob)
    bad[-1] ^= 0xFF
    assert not decode_deletion_vector(bytes(bad)).crc_valid
    with pytest.raises(MalformedFile):
        decode_deletion_vector(blob[:-2])
    wrong_magic = bytearray(blob)
    wrong_magic[4] = 0
    from otflens.errors import UnsupportedFeature

    with pytest.raises(UnsupportedFeature):
        decode_deletion_vector(bytes(wrong_magic))


# ------------------------------------------------------------------ parquet
def test_parquet_inspect_and_sampling(wh):
    t = build_v2_table(wh)
    h, storage = load_handle(wh, t)
    f = t.live_data_files()[0]["file_path"]
    r = ParquetReader()
    meta = r.inspect(storage, f)
    assert meta["num_rows"] == 100 and meta["num_row_groups"] == 1
    assert meta["schema"][0]["field_id"] == 1
    col = meta["row_groups"][0]["columns"][0]
    assert col["compression"] == "SNAPPY" and col["statistics"]["min"] == 1 and col["statistics"]["max"] == 100
    page = r.sample(storage, f, columns=["id", "status"], offset=10, limit=5)
    assert [row["id"] for row in page["rows"]] == [11, 12, 13, 14, 15] and page["total_rows"] == 100
    filt = r.sample(storage, f, filters={"id": 42}, count_matches=True)
    assert filt["matching_rows"] == 1 and filt["rows"][0]["id"] == 42
    none = r.sample(storage, f, filters={"id": 100000}, count_matches=True)
    assert none["matching_rows"] == 0 and none["row_groups_skipped_by_statistics"] == 1
    capped = r.sample(storage, f, limit=10_000)
    assert capped["returned"] == 100 and capped["limit"] <= 500


def test_parquet_rejects_unknown_columns_and_garbage(wh):
    t = build_v2_table(wh, name="pq2")
    h, storage = load_handle(wh, t)
    f = t.live_data_files()[0]["file_path"]
    with pytest.raises(ValidationFailed):
        ParquetReader().sample(storage, f, columns=["nope"])
    junk = t.add_orphan("data/junk.parquet", b"this is not parquet at all, definitely not")
    with pytest.raises(MalformedFile):
        ParquetReader().inspect(storage, junk)


# ------------------------------------------------------------------ puffin + deletes
def test_puffin_reader_and_dv_association(wh):
    t = build_v2_table(wh, name="dvread", version=3)
    target = t.live_data_files()[0]["file_path"]
    dvs = t.write_deletion_vectors({target: [0, 5, 6, 7]})
    t.commit("delete", add_deletes=dvs)
    h, storage = load_handle(wh, t)
    info = PuffinReader().inspect(storage, dvs[0]["file_path"])
    assert info["blob_count"] == 1 and info["blobs"][0]["type"] == "deletion-vector-v1"
    assert info["blobs"][0]["properties"]["referenced-data-file"] == target
    res = inspect_deletion_vector(storage, dvs[0]["file_path"], dvs[0]["content_offset"], dvs[0]["content_size_in_bytes"],
                                  referenced_data_file=target, data_file_records=100)
    assert res["cardinality"] == 4 and res["crc32_valid"] and not res["problems"] and res["ranges"] == [[0, 0], [5, 7]]
    res2 = inspect_deletion_vector(storage, dvs[0]["file_path"], dvs[0]["content_offset"], dvs[0]["content_size_in_bytes"], data_file_records=3)
    assert res2["problems"]  # deleted position beyond data file length


def test_puffin_malformed_and_compressed(wh, tmp_path):
    t = build_v2_table(wh, name="pf")
    h, storage = load_handle(wh, t)
    bad = t.add_orphan("metadata/bad.puffin", b"PFA1" + b"\x00" * 40)
    with pytest.raises(MalformedFile):
        PuffinReader().inspect(storage, bad)
    data, _ = write_puffin([({"type": "x", "fields": [1]}, b"abc")])
    flagged = bytearray(data)
    flagged[-8:-4] = struct.pack("<I", 1)  # footer-compressed flag
    p = t.add_orphan("metadata/compressed.puffin", bytes(flagged))
    from otflens.errors import UnsupportedFeature

    with pytest.raises(UnsupportedFeature):
        PuffinReader().inspect(storage, p)


def test_position_and_equality_delete_readers(wh):
    t = build_v2_table(wh, name="delread")
    f = t.live_data_files()[0]["file_path"]
    pos = t.write_position_deletes({f: [1, 2, 3], t.live_data_files()[1]["file_path"]: [4]})
    eq = t.write_equality_deletes({"id": [7, 8]})
    t.commit("delete", add_deletes=[pos, eq])
    h, storage = load_handle(wh, t)
    r = inspect_position_deletes(storage, pos["file_path"])
    assert r["total_rows"] == 4 and r["referenced_data_files"] == 2
    assert {e["file_path"]: e["deleted_rows"] for e in r["deletes_per_data_file"]}[f] == 3
    e = inspect_equality_deletes(storage, eq["file_path"], equality_ids=eq["equality_ids"])
    assert e["columns"][0]["field_id"] == 1 and [row["id"] for row in e["sample"]] == [7, 8]


# ------------------------------------------------------------------ path safety
@pytest.mark.parametrize("bad", [
    "s3://bucket/table/../other/file", "s3://bucket/table/%2e%2e/other", "s3://bucket/table/%252e%252e/x", "s3://bucket/table/a\x00b",
    "s3://bucket/table\\..\\x",
])
def test_path_traversal_blocked(bad):
    with pytest.raises((PathNotAuthorized, ValidationFailed)):
        authorize(bad, ["s3://bucket/table"])


def test_prefix_boundary_and_scheme_normalisation():
    assert authorize("s3a://bucket/table/data/f.parquet", ["s3://bucket/table"]).startswith("s3://bucket/table/")
    with pytest.raises(PathNotAuthorized):
        authorize("s3://bucket/table2/data/f.parquet", ["s3://bucket/table"])  # sibling with common prefix
    with pytest.raises(PathNotAuthorized):
        authorize("s3://other/table/f", ["s3://bucket/table"])
    assert prefix_contains("s3://b/t", "s3://b/t") and not prefix_contains("s3://b/t", "s3://b/tt")
    assert normalize_uri("s3://b/k") == "s3://b/k"


def test_authorized_storage_blocks_and_limits(wh):
    t = build_v2_table(wh, name="authz")
    other = build_v2_table(wh, name="other")
    h, storage = load_handle(wh, t)
    with pytest.raises(PathNotAuthorized):
        storage.read_all(other.live_data_files()[0]["file_path"])
    storage.max_download_bytes = 10
    with pytest.raises(SizeLimitExceeded):
        storage.read_all(t.live_data_files()[0]["file_path"])
    with pytest.raises(SizeLimitExceeded):
        list(storage.stream(t.live_data_files()[0]["file_path"]))


def test_local_storage_root_enforced(wh, tmp_path):
    from otflens.storage.local import LocalStorage
    from otflens.storage.paths import local_to_uri

    outside = tmp_path / "secret.txt"
    outside.write_text("top secret")
    st = LocalStorage([str(wh)])
    with pytest.raises(PathNotAuthorized):
        st.stat(local_to_uri(str(outside)))
    with pytest.raises(PathNotAuthorized):
        LocalStorage([])


# ------------------------------------------------------------------ secrets / SSRF
def test_secret_redaction_everywhere():
    cfg = {"name": "x", "access_key": "AKIAABCDEFGHIJKLMNOP", "secret_access_key": "shhh", "token_ref": "env://TOKEN", "nested": {"password": "pw", "ok": 1},
           "note": "header Bearer abcdefghijklmnopqrstuvwxyz0123456789", "list": [{"api_key": "k"}]}
    out = redact(cfg)
    flat = str(out)
    assert "shhh" not in flat and "AKIAABCDEFGHIJKLMNOP" not in flat and "pw'" not in flat and "abcdefghijklmnop" not in flat
    assert out["token_ref"] == "env://TOKEN" and out["nested"]["ok"] == 1
    assert is_secret_ref("secret://abc") and not is_secret_ref("plain")


def test_secret_refs(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_SECRET", "value-123")
    assert resolve_secret_ref("env://MY_SECRET") == "value-123"
    with pytest.raises(ValidationFailed):
        resolve_secret_ref("env://NOT_SET_ANYWHERE")
    with pytest.raises(ValidationFailed):
        resolve_secret_ref("local://x")  # disabled without OTFLENS_SECRET_FILES_DIR
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "tok").write_text("filesecret\n")
    monkeypatch.setenv("OTFLENS_SECRET_FILES_DIR", str(d))
    from otflens.config import reset_settings_cache

    reset_settings_cache()
    assert resolve_secret_ref("local://tok") == "filesecret"
    with pytest.raises(ValidationFailed):
        resolve_secret_ref("local://../escape")
    assert resolve_secret_ref("secret://k", db_lookup=lambda n: "dbval" if n == "k" else None) == "dbval"


def test_ssrf_protection(monkeypatch):
    with pytest.raises(SsrfBlocked):
        validate_outbound_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(SsrfBlocked):
        validate_outbound_url("file:///etc/passwd")
    with pytest.raises(SsrfBlocked):
        validate_outbound_url("gopher://example.com")
    monkeypatch.setenv("OTFLENS_ALLOW_PRIVATE_ENDPOINTS", "false")
    from otflens.config import reset_settings_cache

    reset_settings_cache()
    with pytest.raises(SsrfBlocked):
        validate_outbound_url("http://127.0.0.1:9000")
    monkeypatch.setenv("OTFLENS_ENDPOINT_ALLOWLIST", '["localhost"]')
    reset_settings_cache()
    assert validate_outbound_url("http://localhost:9000")
    assert storage_for  # keep import used
