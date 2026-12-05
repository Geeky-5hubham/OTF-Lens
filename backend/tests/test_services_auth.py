from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import build_v2_table

from otflens.auth import providers
from otflens.auth.security import (
    LOCK_AFTER,
    authenticate_local,
    create_session,
    decode_token,
    has_permission,
    hash_password,
    map_role,
    revoke_session,
)
from otflens.config import reset_settings_cache
from otflens.db.models import AlertChannel, AlertRule, User
from otflens.db.session import init_db, reset_db_caches, session_scope
from otflens.domain.models import ConnectionProfile, Table, TableFormat, Version
from otflens.errors import AuthenticationFailed, PermissionDenied, ValidationFailed
from otflens.services import alerts, sqlgen, teradata
from otflens.services.config_docs import validate_document


@pytest.fixture
def db(monkeypatch):
    reset_settings_cache()
    reset_db_caches()
    init_db()
    with session_scope() as s:
        yield s
    reset_db_caches()


# ------------------------------------------------------------------ authentication & RBAC
def test_password_policy_lockout_and_sessions(db):
    with pytest.raises(ValidationFailed):
        hash_password("short1")
    with pytest.raises(ValidationFailed):
        hash_password("onlyletterspassword")
    u = User(username="ann", password_hash=hash_password("correct-horse-9"), role="analyst")
    db.add(u)
    db.flush()
    assert authenticate_local(db, "ann", "correct-horse-9").username == "ann"
    for _ in range(LOCK_AFTER):
        with pytest.raises(AuthenticationFailed):
            authenticate_local(db, "ann", "wrong-password-0")
    with pytest.raises(AuthenticationFailed) as e:  # now locked, even with the right password
        authenticate_local(db, "ann", "correct-horse-9")
    assert "locked" in e.value.message.lower()
    with pytest.raises(AuthenticationFailed):
        authenticate_local(db, "nobody", "whatever-123")
    u.locked_until = None
    token, _ = create_session(db, u)
    db.flush()
    assert decode_token(db, token).id == u.id
    revoke_session(db, token)
    db.flush()
    with pytest.raises(AuthenticationFailed):
        decode_token(db, token)
    with pytest.raises(AuthenticationFailed):
        decode_token(db, token + "x")


def test_lockout_threshold_is_configurable_and_cli_unlocks(db, monkeypatch):
    from typer.testing import CliRunner

    from otflens.cli import app as cli_app

    monkeypatch.setenv("OTFLENS_LOGIN_LOCK_AFTER", "2")
    monkeypatch.setenv("OTFLENS_LOGIN_LOCK_MINUTES", "3")
    reset_settings_cache()
    u = User(username="bob", password_hash=hash_password("correct-horse-9"), role="viewer")
    db.add(u)
    db.commit()
    for _ in range(2):
        with pytest.raises(AuthenticationFailed):
            authenticate_local(db, "bob", "wrong-password-0")
    with pytest.raises(AuthenticationFailed) as e:
        authenticate_local(db, "bob", "correct-horse-9")
    assert "3 minute" in (e.value.hint or "") or "2 minute" in (e.value.hint or "")  # reports the remaining time, not a fixed 15
    runner = CliRunner()
    assert runner.invoke(cli_app, ["user", "unlock", "bob"]).exit_code == 0
    db.expire_all()
    assert authenticate_local(db, "bob", "correct-horse-9").username == "bob"
    for _ in range(2):
        with pytest.raises(AuthenticationFailed):
            authenticate_local(db, "bob", "wrong-password-0")
    res = runner.invoke(cli_app, ["user", "reset-password", "bob", "--password", "brand-new-pass-7"])
    assert res.exit_code == 0, res.output
    db.expire_all()
    assert authenticate_local(db, "bob", "brand-new-pass-7").username == "bob"  # reset also unlocks
    assert runner.invoke(cli_app, ["user", "unlock", "nobody"]).exit_code == 1


def test_rbac_matrix():
    assert has_permission("admin", "anything:at-all")
    assert not has_permission("viewer", "downloads:files") and has_permission("analyst", "downloads:files")
    assert not has_permission("analyst", "connections:share") and has_permission("connection_manager", "connections:share")
    assert not has_permission("connection_manager", "admin:users")
    assert map_role(["eng", "otf-admins"], {"otf-admins": "admin"}) == "admin" and map_role(None) == "viewer"
    assert map_role("analyst") == "analyst"
    _ = PermissionDenied


def test_ldap_adapter_with_mock_directory(monkeypatch):
    from ldap3 import MOCK_SYNC, OFFLINE_AD_2012_R2, Connection, Server

    monkeypatch.setenv("OTFLENS_LDAP_SERVER", "ldap.example.test")
    monkeypatch.setenv("OTFLENS_LDAP_USER_DN_TEMPLATE", "cn={username},ou=people,dc=example,dc=test")
    monkeypatch.setenv("OTFLENS_LDAP_GROUP_ROLE_MAP", json.dumps({"cn=otf-analysts,ou=groups,dc=example,dc=test": "analyst"}))
    reset_settings_cache()
    assert providers.ldap_enabled()
    server = Server("mock", get_info=OFFLINE_AD_2012_R2)
    seed = Connection(server, user="cn=admin,dc=example,dc=test", password="x", client_strategy=MOCK_SYNC)
    seed.strategy.add_entry("cn=admin,dc=example,dc=test", {"userPassword": "x", "objectClass": "person"})
    seed.bind()
    seed.strategy.add_entry("cn=lena,ou=people,dc=example,dc=test", {"userPassword": "lena-pass", "objectClass": "person", "mail": "lena@example.test",
                                                                    "displayName": "Lena", "memberOf": ["cn=otf-analysts,ou=groups,dc=example,dc=test"]})
    res = providers.ldap_authenticate("lena", "lena-pass", server_factory=lambda: server)
    assert res["role"] == "analyst" and res["email"] == "lena@example.test"
    with pytest.raises(AuthenticationFailed):
        providers.ldap_authenticate("lena", "bad", server_factory=lambda: server)
    with pytest.raises(AuthenticationFailed):
        providers.ldap_authenticate("lena", "", server_factory=lambda: server)  # empty password would be an anonymous bind


def test_oidc_flow_validates_signature_nonce_and_audience(monkeypatch):
    import jwt
    import responses
    from cryptography.hazmat.primitives.asymmetric import rsa

    monkeypatch.setenv("OTFLENS_OIDC_ISSUER", "http://localhost:9099/realm")
    monkeypatch.setenv("OTFLENS_OIDC_CLIENT_ID", "otflens")
    monkeypatch.setenv("OTFLENS_OIDC_REDIRECT_URI", "http://localhost:8080/api/v1/auth/oidc/callback")
    reset_settings_cache()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class FakeJwks:
        def get_signing_key_from_jwt(self, _t):
            return type("K", (), {"key": key.public_key()})

    def token(nonce="n1", aud="otflens", iss="http://localhost:9099/realm"):
        return jwt.encode({"iss": iss, "aud": aud, "sub": "u1", "exp": datetime.now(UTC) + timedelta(minutes=5), "nonce": nonce, "preferred_username": "olga",
                           "roles": ["analyst"]}, key, algorithm="RS256")

    with responses.RequestsMock(assert_all_requests_are_fired=False):
        pass
    disc = {"issuer": "http://localhost:9099/realm", "authorization_endpoint": "http://localhost:9099/auth", "token_endpoint": "http://localhost:9099/token",
            "jwks_uri": "http://localhost:9099/jwks"}

    def handler(request: httpx.Request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json=disc)
        return httpx.Response(200, json={"id_token": handler.tok})

    real = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "get", lambda url, **kw: real(transport=transport).get(url))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: real(transport=transport).post(url, data=kw.get("data")))
    url, state, nonce = providers.oidc_authorization_url()
    assert url.startswith("http://localhost:9099/auth?") and "state=" in url
    handler.tok = token(nonce)
    ident = providers.oidc_complete("code", state, state, nonce, jwks_client=FakeJwks())
    assert ident["username"] == "olga" and ident["role"] == "analyst"
    with pytest.raises(AuthenticationFailed):
        providers.oidc_complete("code", state, "different-state", nonce, jwks_client=FakeJwks())
    handler.tok = token("wrong-nonce")
    with pytest.raises(AuthenticationFailed):
        providers.oidc_complete("code", state, state, nonce, jwks_client=FakeJwks())
    handler.tok = token(nonce, aud="someone-else")
    with pytest.raises(AuthenticationFailed):
        providers.oidc_complete("code", state, state, nonce, jwks_client=FakeJwks())


# ------------------------------------------------------------------ alerts
def test_alert_rule_evaluation_and_delivery_with_retries(db, monkeypatch):
    from otflens.secure import encrypt_secret  # noqa: F401

    rule = AlertRule(name="r", table_ref="1~x", kind="new_snapshot", config={}, channel_ids=[])
    assert alerts.evaluate(rule, {"current_snapshot_id": "2", "snapshot_count": 2, "schema_signature": "a"}) == []  # first run = baseline only
    rule.last_state = {"current_snapshot_id": "1", "schema_signature": "a"}
    ev = alerts.evaluate(rule, {"current_snapshot_id": "2", "snapshot_count": 2, "schema_signature": "a"})
    assert ev and ev[0]["event"] == "new_snapshot"
    rule.kind, rule.last_state = "schema_change", {"schema_signature": "a", "schema_id": 0}
    assert alerts.evaluate(rule, {"schema_signature": "b", "schema_id": 1})[0]["event"] == "schema_change"
    rule.kind, rule.last_state = "new_findings", {"findings": ["A"]}
    assert alerts.evaluate(rule, {"findings": ["A", "B"]})[0]["findings"] == ["B"]
    rule.kind, rule.config, rule.last_state = "threshold", {"metric": "health_overall", "op": "<", "value": 70}, {"health_overall": 90}
    assert alerts.evaluate(rule, {"health_overall": 60})[0]["event"] == "threshold"
    assert alerts.evaluate(rule, {"health_overall": 95}) == []
    rule.last_state = {"health_overall": 60}
    assert alerts.evaluate(rule, {"health_overall": 55}) == []  # already breached: no re-alert
    with pytest.raises(ValidationFailed):
        alerts.validate_rule("threshold", {"metric": "bogus", "op": "<", "value": 1})

    ch = AlertChannel(name="hook", kind="slack", url_ref="env://TEST_HOOK_URL")
    db.add_all([ch, rule])
    db.flush()
    monkeypatch.setenv("TEST_HOOK_URL", "http://localhost:9/hook-with-secret-token")
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        return httpx.Response(500) if len(calls) < 3 else httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    payload = alerts.format_payload("slack", rule, "sales.orders", [{"detail": "Bearer abcdefghijklmnopqrstuvwxyz0123456789 leaked?"}])
    assert "abcdefghijklmnop" not in json.dumps(payload)  # secret-safe payload
    d = alerts.deliver(db, ch, rule, payload, backoff=0, client=client)
    assert d.status == "delivered" and d.attempts == 3
    calls.clear()
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    d2 = alerts.deliver(db, ch, rule, payload, backoff=0, client=bad)
    assert d2.status == "failed" and d2.attempts == 1 and "404" in d2.error  # client errors are not retried


def test_alert_rule_run_against_real_table(db, wh, monkeypatch):
    """End-to-end: baseline, a new commit, delivery to a mocked webhook."""
    from datetime import date

    from conftest import make_rows

    from otflens.db.models import Connection
    from otflens.demo.fixtures import DataFileSpec
    from otflens.services import table_service
    from otflens.storage.paths import local_to_uri

    t = build_v2_table(wh, name="watched")
    u = User(username="w", password_hash=hash_password("watcher-pass-1"), role="admin")
    c = Connection(name="c", owner_id=None, shared=True, catalog_type="path", storage_type="local", storage_config={"root": str(wh)},
                   allowed_prefixes=[local_to_uri(str(wh))])
    db.add_all([u, c])
    db.flush()
    ref = table_service.make_table_ref(c.id, t.location)
    ch = AlertChannel(name="h", kind="webhook", url_ref="env://TEST_HOOK_URL")
    db.add(ch)
    db.flush()
    rule = AlertRule(name="snap", table_ref=ref, kind="new_snapshot", config={}, channel_ids=[ch.id], owner_id=u.id)
    db.add(rule)
    db.flush()
    monkeypatch.setenv("TEST_HOOK_URL", "http://localhost:9/h")
    seen = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(json.loads(r.content)), httpx.Response(200))[1]))
    first = alerts.run_rule(db, rule, owner=u, client=client)
    assert first["baseline_recorded"] and not first["events"] and not seen
    t.commit("append", add=[DataFileSpec(make_rows(9000, 5, "EU", date(2026, 11, 9)), {"region": "EU"})])
    second = alerts.run_rule(db, rule, owner=u, client=client)
    assert second["events"][0]["event"] == "new_snapshot" and second["deliveries"][0]["status"] == "delivered"
    assert seen and seen[0]["rule"] == "snap" and "Bearer" not in json.dumps(seen[0])
    assert alerts.run_rule(db, rule, owner=u, client=client)["events"] == []


# ------------------------------------------------------------------ teradata / sql / ddl
def _table(**kw) -> Table:
    base = dict(ident="sales.orders", name="orders", namespace=["sales"], format=TableFormat.ICEBERG, format_version=2, location="s3://b/sales/orders",
                current_version_id="10", refs=[])
    base.update(kw)
    return Table(**base)


def test_compat_rules_never_invent_claims(wh):
    t = build_v2_table(wh, name="compat", version=3)
    from conftest import load_handle

    h, _ = load_handle(wh, t)
    target = t.live_data_files()[0]["file_path"]
    t.commit("delete", add_deletes=t.write_deletion_vectors({target: [1]}))
    h, _ = load_handle(wh, t)
    res = teradata.evaluate(h.capabilities())
    used = {f["id"] for f in res["features_used"]}
    assert {"iceberg_v3", "deletion_vectors", "row_lineage", "transform_identity"} <= used
    for rel in res["releases"]:
        if not rel["illustrative"]:
            assert all(f["status"] == "unknown" and f["requires_confirmation"] for f in rel["features"])
            assert rel["verdict"] == "unverified"
    demo = next(r for r in res["releases"] if r["illustrative"])
    assert demo["verdict"] == "incompatible_features"
    assert next(f for f in demo["features"] if f["feature"] == "deletion_vectors")["status"] == "unsupported"


def test_compat_document_validation_rejects_unsourced_claims():
    doc = ("schema_version: 1\nreleases: [{id: r1, name: R1}]\nfeatures: [{id: f1, label: F, detect: uses_nested_types}]\n"
           "matrix:\n  r1:\n    f1: {status: supported, requires_confirmation: false}\n")
    with pytest.raises(ValidationFailed):
        validate_document("teradata_compat", doc)
    ok = doc.replace("requires_confirmation: false", "requires_confirmation: false, source: 'doc-123'")
    validate_document("teradata_compat", ok)
    with pytest.raises(ValidationFailed):
        validate_document("teradata_compat", ok.replace("supported", "yes-sure"))


def test_sql_generation_from_metadata():
    versions = [Version(version_id="10", timestamp_ms=1_700_000_000_000)]
    out = sqlgen.generate(_table(refs=[]), versions, "spark", snapshot_id="10", catalog="prod")
    texts = {s["feature"]: s["text"] for s in out["snippets"] if s.get("available")}
    assert "`prod`.`sales`.`orders`" in texts["read_table"] and "VERSION AS OF 10" in texts["read_snapshot"]
    assert "TIMESTAMP AS OF '2023-11-14 22:13:20.000'" in texts["read_timestamp"]
    assert "`prod`.`sales`.`orders`.snapshots" in texts["metadata_snapshots"]
    tr = sqlgen.generate(_table(), versions, "trino", snapshot_id="10")
    t2 = {s["feature"]: s["text"] for s in tr["snippets"] if s.get("available")}
    assert '"sales"."orders$snapshots"' in t2["metadata_snapshots"] and "FOR VERSION AS OF 10" in t2["read_snapshot"]
    td = sqlgen.generate(_table(), versions, "teradata", snapshot_id="10", catalog="my_lake")
    snippets = {s["feature"]: s for s in td["snippets"]}
    assert snippets["read_table"]["sql"] == 'SELECT TOP 100 * FROM "my_lake"."sales"."orders";'
    assert snippets["read_table"]["verified"] is False
    assert snippets["read_snapshot"]["sql"] == 'SELECT TOP 100 * FROM "my_lake"."sales"."orders" FOR SNAPSHOT AS OF \'10\';'
    assert snippets["read_snapshot"]["verified"] is False
    assert snippets["read_timestamp"]["sql"] == 'SELECT TOP 100 * FROM "my_lake"."sales"."orders" FOR SNAPSHOT AS OF TIMESTAMP \'2023-11-14 22:13:20.000\';'
    for feature, function in (("metadata_snapshots", "TD_SNAPSHOTS"), ("metadata_manifests", "TD_MANIFESTS"),
                              ("metadata_history", "TD_HISTORY"), ("metadata_partitions", "TD_PARTITIONS")):
        assert snippets[feature]["sql"] == f'SELECT * FROM TD_SYSFNLIB.{function}(ON "my_lake"."sales"."orders") AS m;'
        assert snippets[feature]["verified"] is False
    assert snippets["metadata_files"]["available"] is False
    assert snippets["metadata_refs"]["available"] is False
    assert 'we"ird' not in sqlgen.quote_ident('we"ird', "double").replace('""', "")
    with pytest.raises(ValidationFailed):
        sqlgen.generate(_table(), versions, "spark", snapshot_id="999")
    with pytest.raises(ValidationFailed):
        sqlgen.generate(_table(), versions, "oracle")
    path_only = sqlgen.generate(_table(namespace=[], ident="s3://b/x"), versions, "spark")
    assert any("storage path" in w for w in path_only["warnings"])


def test_ddl_escaping_and_no_secret_leak():
    p = ConnectionProfile(name="prod_lake", catalog_type="glue", catalog_config={"region": "eu-west-1", "catalog_id": "123456789012",
                                                                                   "secret_access_key_ref": "secret://super-hidden-name"},
                          storage_type="s3", storage_config={"bucket": "lake", "region": "eu-west-1"}, allowed_prefixes=["s3://lake/warehouse/"])
    out = sqlgen.generate_ddl(p, datalake_name="x'; DROP DATABASE y; --")
    script = out["script"]
    assert '"x\'; DROP DATABASE y; --"' in script  # identifier is double-quoted; the single quote cannot terminate anything
    assert "<SET_SECRET_ACCESS_KEY>" in script and "storage_region ('eu-west-1')" in script and "catalog_type ('glue')" in script
    assert "REPLACE AUTHORIZATION prod_lake_storage_auth" in script and "AS INVOKER TRUSTED" in script
    assert "catalog_location ('s3://lake/warehouse/')" in script and "storage_location ('s3://lake/warehouse/')" in script
    assert any("working user-supplied example" in w for w in out["warnings"])
    separate = sqlgen.generate_ddl(p, authorization_name="storage_auth", catalog_authorization_name="catalog_auth")
    assert "REPLACE AUTHORIZATION catalog_auth" in separate["script"]
    assert "CATALOG catalog_auth," in separate["script"]
    assert "STORAGE storage_auth" in separate["script"]
    assert len(separate["statements"]) == 3
    rest = sqlgen.generate_ddl(ConnectionProfile(name="r", catalog_type="rest", catalog_config={"uri": "https://cat.example.com"}, storage_type="s3",
                                                  storage_config={"region": "us-east-1"}, allowed_prefixes=["s3://b/w/"]))
    assert any("UNVERIFIED" in w for w in rest["warnings"])  # only the Glue shape is confirmed
    with pytest.raises(ValidationFailed):
        sqlgen.quote_str("bad\x00value")
    assert sqlgen.quote_str("it's") == "'it''s'"
    with pytest.raises(ValidationFailed):
        sqlgen.generate_ddl(p, release="nonexistent")
    _ = time
