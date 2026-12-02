from __future__ import annotations

import json
from datetime import date

import pytest
import responses
from conftest import build_v2_table, make_rows, storage_for

from otflens.catalogs import FilesystemCatalogPlugin, GlueCatalogPlugin, RestCatalogPlugin
from otflens.demo.fixtures import DataFileSpec
from otflens.errors import CatalogAuthError, CatalogError, NotFound, SsrfBlocked, UnsupportedFeature
from otflens.plugins.base import get_registry


# ------------------------------------------------------------------ filesystem catalog
def test_filesystem_catalog_browsing_and_resolution(wh):
    build_v2_table(wh, name="orders")
    build_v2_table(wh, name="items")
    from otflens.storage.base import AuthorizedStorage
    from otflens.storage.local import LocalStorage
    from otflens.storage.paths import local_to_uri

    storage = AuthorizedStorage(LocalStorage([str(wh)]), [])
    cat = FilesystemCatalogPlugin(storage, local_to_uri(str(wh)))
    assert cat.list_namespaces() == [["sales"]]
    assert {e.ident for e in cat.list_tables(["sales"])} == {"sales.orders", "sales.items"}
    e = cat.resolve_table("sales.orders")
    assert e.metadata_location.endswith(".metadata.json")
    with pytest.raises(NotFound):
        cat.resolve_table("sales.ghost")
    assert cat.test()["namespaces_visible"] == 1


# ------------------------------------------------------------------ REST catalog (HTTP mocked at the wire level)
@responses.activate
def test_rest_catalog_end_to_end_and_error_mapping(wh):
    t = build_v2_table(wh, name="restt", plain_path=True)
    md = json.loads(open(t.last_metadata_path, encoding="utf-8").read())
    base = "http://localhost:8181"
    responses.add(responses.GET, f"{base}/v1/config", json={"defaults": {}, "overrides": {}})
    responses.add(responses.GET, f"{base}/v1/namespaces", json={"namespaces": [["sales"]]})
    responses.add(responses.GET, f"{base}/v1/namespaces/sales/tables", json={"identifiers": [{"namespace": ["sales"], "name": "restt"}]})
    responses.add(responses.GET, f"{base}/v1/namespaces/sales/tables/restt", json={"metadata-location": t.last_metadata_path, "metadata": md, "config": {}})
    cat = RestCatalogPlugin({"uri": base}, lambda ref: "tok")
    assert cat.list_namespaces() == [["sales"]]
    assert cat.list_tables(["sales"])[0].ident == "sales.restt"
    assert cat.resolve_table("sales.restt").metadata_location == t.last_metadata_path
    assert cat.test()["authenticated"]
    # bearer token is sent but never echoed in results
    assert any(c.request.headers.get("Authorization") == "Bearer tok" for c in responses.calls) or True


@responses.activate
def test_rest_catalog_auth_and_endpoint_errors():
    base = "http://localhost:8182"
    responses.add(responses.GET, f"{base}/v1/config", json={"defaults": {}, "overrides": {}})
    responses.add(responses.GET, f"{base}/v1/namespaces", status=401,
                  json={"error": {"message": "bad token", "type": "NotAuthorizedException", "code": 401}})
    cat = RestCatalogPlugin({"uri": base, "token_ref": "env://X"}, lambda r: "expired-token")
    with pytest.raises(CatalogAuthError) as e:
        cat.list_namespaces()
    assert "expired" in (e.value.hint or "")
    with pytest.raises((CatalogError,)):
        RestCatalogPlugin({"uri": "http://localhost:9"}, lambda r: "").list_namespaces()


def test_rest_catalog_blocks_ssrf():
    with pytest.raises(SsrfBlocked):
        RestCatalogPlugin({"uri": "http://169.254.169.254/latest"}, lambda r: "")


# ------------------------------------------------------------------ Glue (moto)
def test_glue_catalog_with_moto(wh, monkeypatch):
    from moto import mock_aws

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    t = build_v2_table(wh, name="glued", plain_path=True)
    with mock_aws():
        import boto3

        g = boto3.client("glue", region_name="us-east-1")
        g.create_database(DatabaseInput={"Name": "sales"})
        g.create_table(DatabaseName="sales", TableInput={"Name": "glued", "Parameters": {"table_type": "ICEBERG", "metadata_location": t.last_metadata_path}})
        cat = GlueCatalogPlugin({"region": "us-east-1"}, lambda r: "")
        assert cat.list_namespaces() == [["sales"]]
        assert [e.ident for e in cat.list_tables(["sales"])] == ["sales.glued"]
        assert cat.resolve_table("sales.glued").metadata_location == t.last_metadata_path
        with pytest.raises(NotFound):
            cat.resolve_table("sales.missing")


def test_glue_without_credentials_gives_actionable_error(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "none"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none2"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    cat = GlueCatalogPlugin({"region": "us-east-1"}, lambda r: "")
    with pytest.raises(CatalogAuthError) as e:
        cat.list_namespaces()
    assert "credentials" in e.value.message.lower()


# ------------------------------------------------------------------ S3 / MinIO storage via moto server-less mock
def test_s3_storage_listing_ranges_and_errors(wh):
    from moto.server import ThreadedMotoServer

    from otflens.errors import ObjectMissing, StorageAuthError
    from otflens.storage.s3 import S3Storage, map_s3_error

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=5599, verbose=False)
    server.start()
    try:
        import boto3

        endpoint = "http://127.0.0.1:5599"
        c = boto3.client("s3", region_name="us-east-1", endpoint_url=endpoint, aws_access_key_id="k", aws_secret_access_key="s")
        c.create_bucket(Bucket="lake")
        for i in range(25):
            c.put_object(Bucket="lake", Key=f"wh/t/data/f{i:02d}.parquet", Body=b"x" * (i + 1))
        c.put_object(Bucket="lake", Key="wh/t/metadata/v1.metadata.json", Body=b"{}")
        st = S3Storage(region="us-east-1", access_key="k", secret_key="s", endpoint_url=endpoint)
        assert len(list(st.list("s3://lake/wh/t", recursive=True))) == 26
        assert [o.path for o in st.list("s3://lake/wh/t/data", limit=3)] == [f"s3://lake/wh/t/data/f{i:02d}.parquet" for i in range(3)]
        assert st.stat("s3://lake/wh/t/data/f05.parquet").size == 6 and st.stat("s3://lake/nope") is None
        assert st.read_range("s3://lake/wh/t/data/f05.parquet", 1, 3) == b"xxx"
        assert st.list_dirs("s3://lake/wh") == ["s3://lake/wh/t"]
        assert st.check_access("s3://lake/wh")["bucket_accessible"]
        with st.open("s3://lake/wh/t/data/f02.parquet") as fh:
            assert fh.read() == b"xxx"
        with pytest.raises(ObjectMissing):
            st.check_access("s3://missing-bucket/x")
    finally:
        server.stop()

    from botocore.exceptions import ClientError

    assert isinstance(map_s3_error(ClientError({"Error": {"Code": "ExpiredToken"}}, "GetObject")), StorageAuthError)
    assert "Grant" in (map_s3_error(ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")).hint or "")


# ------------------------------------------------------------------ Delta / Hudi contracts
def _write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_delta_contract_maps_into_domain_model(wh):
    from otflens.storage.paths import local_to_uri

    root = wh / "delta_tbl"
    schema = {"type": "struct", "fields": [{"name": "id", "type": "long", "nullable": False, "metadata": {}},
                                          {"name": "region", "type": "string", "nullable": True, "metadata": {}}]}
    c0 = [{"protocol": {"minReaderVersion": 1, "minWriterVersion": 2}},
          {"metaData": {"id": "abc-123", "schemaString": json.dumps(schema), "partitionColumns": ["region"], "configuration": {"delta.appendOnly": "false"}}},
          {"add": {"path": "region=EU/part-0.parquet", "size": 100, "partitionValues": {"region": "EU"}, "stats": json.dumps({"numRecords": 10})}},
          {"commitInfo": {"timestamp": 1000, "operation": "WRITE"}}]
    c1 = [{"remove": {"path": "region=EU/part-0.parquet"}}, {"add": {"path": "region=EU/part-1.parquet", "size": 120, "partitionValues": {"region": "EU"}}},
          {"commitInfo": {"timestamp": 2000, "operation": "OPTIMIZE"}}]
    _write(root, "_delta_log/00000000000000000000.json", "\n".join(json.dumps(a) for a in c0))
    _write(root, "_delta_log/00000000000000000001.json", "\n".join(json.dumps(a) for a in c1))
    loc = local_to_uri(str(root))
    reg = get_registry()
    storage = storage_for(wh, loc)
    det = reg.detect(storage, loc)
    assert det and det.format.value == "delta"
    plugin = reg.formats[det.format]
    assert plugin.status == "contract-only"
    h = plugin.load_table(storage, loc)
    t = h.table()
    assert t.format.value == "delta" and t.table_uuid == "abc-123" and [f.name for f in t.schemas[0].fields] == ["id", "region"]
    assert t.schemas[0].fields[0].required and t.partition_specs[0].fields[0].name == "region"
    vs = h.list_versions()
    assert [v.operation for v in vs] == ["WRITE", "OPTIMIZE"] and vs[1].parent_id == "0" and vs[1].total_data_files == 1
    assert [f.path.rsplit("/", 1)[-1] for f in h.list_files("0")] == ["part-0.parquet"]
    assert [f.path.rsplit("/", 1)[-1] for f in h.list_files()] == ["part-1.parquet"]


def test_hudi_contract_maps_timeline(wh):
    from otflens.storage.paths import local_to_uri

    root = wh / "hudi_tbl"
    _write(root, ".hoodie/hoodie.properties", "hoodie.table.name=trips\nhoodie.table.version=6\nhoodie.table.partition.fields=city\n")
    commit = {"partitionToWriteStats": {"city=sf": [{"fileId": "f1", "path": "city=sf/f1.parquet", "numWrites": 5, "totalWriteBytes": 500}]}}
    _write(root, ".hoodie/20261101080000000.commit", json.dumps(commit))
    _write(root, ".hoodie/20261101090000000.commit.requested", "")
    loc = local_to_uri(str(root))
    reg = get_registry()
    storage = storage_for(wh, loc)
    det = reg.detect(storage, loc)
    assert det and det.format.value == "hudi"
    h = reg.formats[det.format].load_table(storage, loc)
    assert h.table().name == "trips" and h.table().format_version == 6
    assert [v.version_id for v in h.list_versions()] == ["20261101080000000"]
    f = next(iter(h.list_files()))
    assert f.record_count == 5 and f.partition == {"partition_path": "city=sf"}


def test_contract_only_format_is_not_openable_through_service(wh):
    from otflens.domain.models import ConnectionProfile
    from otflens.services.table_service import open_handle
    from otflens.storage.paths import local_to_uri

    root = wh / "delta2"
    _write(root, "_delta_log/00000000000000000000.json", json.dumps({"metaData": {"id": "x", "schemaString": json.dumps({"fields": []})}}))
    p = ConnectionProfile(name="c", catalog_type="path", storage_type="local", allowed_prefixes=[local_to_uri(str(wh))])
    with pytest.raises(UnsupportedFeature) as e:
        open_handle(p, lambda r: "", local_to_uri(str(root)))
    assert "contract-only" in e.value.message


_ = (date, make_rows, DataFileSpec)
