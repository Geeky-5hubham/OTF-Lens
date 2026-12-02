from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from otflens.config import reset_settings_cache
from otflens.db.session import reset_db_caches

runner = CliRunner()


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("OTFLENS_DEMO_MODE", "true")
    monkeypatch.setenv("OTFLENS_DEMO_WAREHOUSE", str(tmp_path / "demo"))
    reset_settings_cache()
    reset_db_caches()
    from otflens.cli import app
    from otflens.demo import seed

    assert seed.main([]) == 0
    yield app
    reset_db_caches()


def test_cli_end_to_end(cli, tmp_path):
    name = "OTF Lens Demo (sample data)"
    r = runner.invoke(cli, ["connection", "list"])
    assert r.exit_code == 0 and "secret_access_key" not in r.output.replace("secret_access_key_ref", "")
    r = runner.invoke(cli, ["connection", "test", "-c", name])
    assert r.exit_code == 0 and json.loads(r.output)["ok"]
    r = runner.invoke(cli, ["catalog", "list", "-c", name])
    assert "sales" in json.loads(r.output)
    r = runner.invoke(cli, ["catalog", "list", "-c", name, "--namespace", "sales"])
    assert json.loads(r.output)[0]["ident"] == "sales.orders"
    r = runner.invoke(cli, ["table", "inspect", "sales.orders", "-c", name])
    assert json.loads(r.output)["table"]["format_version"] == 2
    snaps = json.loads(runner.invoke(cli, ["snapshot", "list", "sales.orders", "-c", name]).output)
    d = runner.invoke(cli, ["snapshot", "diff", "sales.orders", "-c", name, "--from", snaps[0]["version_id"], "--to", snaps[-1]["version_id"]])
    assert json.loads(d.output)["totals"]["added_data_files"] > 0
    f = runner.invoke(cli, ["files", "list", "sales.orders", "-c", name, "--limit", "2"])
    assert len(json.loads(f.output)["items"]) == 2
    csv = runner.invoke(cli, ["files", "list", "sales.orders", "-c", name, "--csv"])
    assert csv.output.splitlines()[0].startswith("path,file_type")
    diag = runner.invoke(cli, ["diagnostics", "run", "ops.needs_attention", "-c", name, "--no-storage", "--fail-on", "critical"])
    assert diag.exit_code == 0  # storage checks skipped, nothing critical without a storage listing
    diag2 = runner.invoke(cli, ["diagnostics", "run", "ops.needs_attention", "-c", name, "--fail-on", "critical"])
    assert diag2.exit_code == 3  # missing live data file is critical
    out = tmp_path / "r.html"
    assert runner.invoke(cli, ["report", "export", "sales.orders", "-c", name, "-o", str(out), "--no-storage"]).exit_code == 0
    assert "OTF Lens report" in out.read_text(encoding="utf-8")
    g = tmp_path / "g.json"
    assert runner.invoke(cli, ["golden", "export", "sales.orders", "-c", name, "-o", str(g)]).exit_code == 0
    assert runner.invoke(cli, ["golden", "compare", "sales.orders", "-c", name, "--golden", str(g)]).exit_code == 0
    data = json.loads(g.read_text())
    data["counts"]["snapshots"] = 99
    g.write_text(json.dumps(data))
    assert runner.invoke(cli, ["golden", "compare", "sales.orders", "-c", name, "--golden", str(g)]).exit_code == 1
    bad = runner.invoke(cli, ["table", "inspect", "sales.orders", "-c", "nope"])
    assert bad.exit_code == 1 and "not found" in bad.output.lower()
