"""Single-container hosting: the API serves the built web UI and accepts hosted-Postgres URLs."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from otflens.config import Settings, reset_settings_cache
from otflens.db.session import reset_db_caches


@pytest.fixture
def web_client(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app-abc123.js").write_text("console.log('otf')", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    monkeypatch.setenv("OTFLENS_FRONTEND_DIST", str(dist))
    reset_settings_cache()
    reset_db_caches()
    from otflens.api.app import create_app

    with TestClient(create_app()) as c:
        yield c
    reset_db_caches()


def test_spa_routes_return_index(web_client):
    for path in ("/", "/login", "/t/abc/diagnostics"):
        r = web_client.get(path)
        assert r.status_code == 200 and 'id=root' in r.text
        assert r.headers["cache-control"] == "no-store"


def test_static_assets_are_served_and_cached(web_client):
    r = web_client.get("/assets/app-abc123.js")
    assert r.status_code == 200 and "otf" in r.text
    assert "immutable" in r.headers["cache-control"]
    assert web_client.get("/favicon.svg").status_code == 200
    assert web_client.get("/assets/missing.js").status_code == 404


def test_api_and_system_routes_are_not_shadowed(web_client):
    assert web_client.get("/healthz").json()["status"] == "ok"
    r = web_client.get("/api/v1/connections")
    assert r.status_code == 401 and r.json()["error"]["code"] == "authentication_failed"
    missing = web_client.get("/api/v1/does-not-exist")
    assert missing.status_code == 404 and "error" in missing.json()


def test_path_traversal_does_not_escape_dist(web_client):
    r = web_client.get("/..%2Fsecret.txt")
    assert "outside" not in r.text


def test_ui_not_served_without_setting(tmp_path, monkeypatch):
    monkeypatch.delenv("OTFLENS_FRONTEND_DIST", raising=False)
    reset_settings_cache()
    reset_db_caches()
    from otflens.api.app import create_app

    with TestClient(create_app()) as c:
        assert c.get("/login").status_code == 404
    reset_db_caches()


@pytest.mark.parametrize("url", ["postgres://u:p@h/db?sslmode=require", "postgresql://u:p@h/db?sslmode=require"])
def test_hosted_postgres_urls_use_psycopg_driver(url):
    assert Settings(database_url=url).database_url == "postgresql+psycopg://u:p@h/db?sslmode=require"


def test_explicit_driver_and_sqlite_urls_unchanged():
    assert Settings(database_url="postgresql+psycopg://u@h/db").database_url == "postgresql+psycopg://u@h/db"
    assert Settings(database_url="sqlite:///./x.db").database_url == "sqlite:///./x.db"

# ----------------------------------------------------------------------------- multi-user secret isolation


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("OTFLENS_LOGIN_RATE_LIMIT_PER_MINUTE", "1000")
    reset_settings_cache()
    reset_db_caches()
    from otflens.api.app import create_app

    with TestClient(create_app()) as c:
        tok = c.post("/api/v1/auth/login", json={"username": "admin", "password": "admin-test-pass-1"}).json()["access_token"]
        c.headers.update({"Authorization": "Bearer " + tok})
        for name, role in (("alice", "connection_manager"), ("mallory", "connection_manager")):
            assert c.post("/api/v1/admin/users", json={"username": name, "password": f"{name}-pass-1234", "role": role}).status_code == 201
        yield c
    reset_db_caches()


def _as(api, name):
    tok = api.post("/api/v1/auth/login", json={"username": name, "password": f"{name}-pass-1234"}).json()["access_token"]
    return {"Authorization": "Bearer " + tok}


def _conn(name, **storage):
    return {"name": name, "catalog_type": "path", "storage_type": "s3", "allowed_prefixes": ["s3://bucket/wh/"],
            "storage_config": {"region": "us-east-1", **storage}}


def test_env_refs_blocked_for_users_when_disabled(api, monkeypatch):
    monkeypatch.setenv("OTFLENS_ALLOW_SERVER_SECRET_REFS", "false")
    reset_settings_cache()
    m = _as(api, "mallory")
    body = _conn("steal", access_key_id_ref="env://OTFLENS_SECRET_KEY", secret_access_key_ref="env://OTFLENS_DATABASE_URL")
    r = api.post("/api/v1/connections", json=body, headers=m)
    assert r.status_code == 403 and "env://" in r.json()["error"]["message"]
    assert api.post("/api/v1/connections/test", json=body, headers=m).status_code == 403
    # raw values (stored encrypted, owned by the user) still work, and administrators keep env:// access
    assert api.post("/api/v1/connections", json=_conn("mine", access_key_id="AKIAEXAMPLE", secret_access_key="x"), headers=m).status_code == 201
    assert api.post("/api/v1/connections", json=_conn("ops", access_key_id_ref="env://AWS_KEY")).status_code == 201


def test_env_refs_allowed_by_default(api):
    m = _as(api, "mallory")
    assert api.post("/api/v1/connections", json=_conn("lan", access_key_id_ref="env://AWS_KEY"), headers=m).status_code == 201


def test_users_cannot_reference_list_or_overwrite_others_secrets(api):
    a, m = _as(api, "alice"), _as(api, "mallory")
    ref = api.post("/api/v1/secrets", json={"name": "alice-key", "value": "AKIAALICE"}, headers=a).json()["ref"]
    assert api.post("/api/v1/connections", json=_conn("a", access_key_id_ref=ref), headers=a).status_code == 201
    stolen = api.post("/api/v1/connections", json=_conn("m", access_key_id_ref=ref), headers=m)
    assert stolen.status_code == 403 and "do not own" in stolen.json()["error"]["message"]
    assert api.post("/api/v1/connections/test", json=_conn("m", access_key_id_ref=ref), headers=m).status_code == 403
    assert [s["name"] for s in api.get("/api/v1/secrets", headers=m).json()["items"]] == []
    assert "alice-key" in [s["name"] for s in api.get("/api/v1/secrets").json()["items"]]
    assert api.post("/api/v1/secrets", json={"name": "alice-key", "value": "evil"}, headers=m).status_code == 409
    assert api.post("/api/v1/secrets", json={"name": "alice-key", "value": "AKIAALICE2"}, headers=a).status_code == 201
