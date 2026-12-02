"""Shared fixtures: real generated Iceberg tables on a temp local filesystem."""

from __future__ import annotations

import os
from datetime import date, datetime

import pyarrow as pa
import pytest

from otflens.config import reset_settings_cache
from otflens.demo.fixtures import DataFileSpec, IcebergFixtureTable, LocalWriter, days
from otflens.plugins.base import get_registry
from otflens.storage.base import AuthorizedStorage
from otflens.storage.local import LocalStorage
from otflens.storage.paths import local_to_uri

SCHEMA = [
    {"id": 1, "name": "id", "required": True, "type": "long"},
    {"id": 2, "name": "region", "required": False, "type": "string"},
    {"id": 3, "name": "amount", "required": False, "type": "double"},
    {"id": 4, "name": "order_date", "required": False, "type": "date"},
    {"id": 5, "name": "status", "required": False, "type": "string"},
]


def make_rows(start: int, n: int, region: str, d: date, status: str = "NEW") -> pa.Table:
    return pa.table({
        "id": pa.array(range(start, start + n), pa.int64()),
        "region": pa.array([region] * n),
        "amount": pa.array([float(i) * 1.5 for i in range(n)]),
        "order_date": pa.array([d] * n, pa.date32()),
        "status": pa.array([status] * n),
    })


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("OTFLENS_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("OTFLENS_LOCAL_STORAGE_ROOTS", f'["{(tmp_path / "wh").as_posix()}"]')
    monkeypatch.setenv("OTFLENS_DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("OTFLENS_ENV", "test")
    monkeypatch.setenv("OTFLENS_SECRET_KEY", "test-secret-key-for-unit-tests-0123456789")
    monkeypatch.setenv("OTFLENS_BOOTSTRAP_ADMIN_PASSWORD", "admin-test-pass-1")
    monkeypatch.setenv("OTFLENS_ALLOW_PRIVATE_ENDPOINTS", "true")
    reset_settings_cache()
    yield
    from otflens.services import config_docs

    config_docs.set_override_provider(None)
    reset_settings_cache()


@pytest.fixture
def wh(tmp_path):
    p = tmp_path / "wh"
    p.mkdir(exist_ok=True)
    return p


def storage_for(wh, location: str) -> AuthorizedStorage:
    return AuthorizedStorage(LocalStorage([str(wh)]), [location])


def loc(wh, *parts: str) -> str:
    return local_to_uri(str(wh.joinpath(*parts)))


def build_v2_table(wh, *, name: str = "orders", version: int = 2, plain_path: bool = False) -> IcebergFixtureTable:
    location = (wh / "sales" / name).as_posix() if plain_path else loc(wh, "sales", name)
    part = [{"name": "region", "transform": "identity", "source-id": 2, "field-id": 1000}]
    t = IcebergFixtureTable(LocalWriter(), location, SCHEMA, format_version=version, partition_fields=part, name=name,
                            properties={"write.target-file-size-bytes": "134217728"})
    t.commit("append", add=[DataFileSpec(make_rows(1, 100, "EU", date(2026, 11, 1)), {"region": "EU"}),
                            DataFileSpec(make_rows(101, 100, "US", date(2026, 11, 1)), {"region": "US"})], app_id="spark-3.5")
    t.commit("append", add=[DataFileSpec(make_rows(201, 50, "EU", date(2026, 11, 2)), {"region": "EU"})], app_id="spark-3.5")
    return t


def load_handle(wh, table: IcebergFixtureTable):
    registry = get_registry()
    storage = storage_for(wh, table.location)
    return registry.formats[next(iter(registry.formats))].load_table(storage, table.location), storage


__all__ = ["datetime", "days", "os", "SCHEMA", "make_rows", "build_v2_table", "load_handle", "storage_for", "loc"]
