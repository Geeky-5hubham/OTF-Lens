"""OTF Lens command line. Runs the same application services as the API/UI, in-process, against the configured database.

The CLI acts with the privileges of whoever can run it on the server (it reads OTFLENS_* configuration and secrets), so
protect it like the server itself. It is read-only with respect to tables.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select

from otflens.db.models import Connection
from otflens.db.session import init_db, session_scope
from otflens.errors import OtfLensError

app = typer.Typer(no_args_is_help=True, help="OTF Lens - open table format metadata explorer (read-only).")
connection_app = typer.Typer(help="Connection profiles", no_args_is_help=True)
catalog_app = typer.Typer(help="Catalog browsing", no_args_is_help=True)
table_app = typer.Typer(help="Table inspection", no_args_is_help=True)
snapshot_app = typer.Typer(help="Snapshots", no_args_is_help=True)
files_app = typer.Typer(help="Files", no_args_is_help=True)
diag_app = typer.Typer(help="Diagnostics", no_args_is_help=True)
report_app = typer.Typer(help="Reports and exports", no_args_is_help=True)
golden_app = typer.Typer(help="Golden metadata for CI regression", no_args_is_help=True)
user_app = typer.Typer(help="Local user accounts (acts directly on the database; protect like the server)", no_args_is_help=True)
for name, sub in (("connection", connection_app), ("catalog", catalog_app), ("table", table_app), ("snapshot", snapshot_app), ("files", files_app),
                  ("diagnostics", diag_app), ("report", report_app), ("golden", golden_app), ("user", user_app)):
    app.add_typer(sub, name=name)

ConnOpt = Annotated[str, typer.Option("--connection", "-c", help="Connection profile name")]
TableArg = Annotated[str, typer.Argument(help="Catalog identifier 'ns.table' or a storage location")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output")]


def _out(obj: Any, as_json: bool = True) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


def _fail(exc: Exception) -> None:
    if isinstance(exc, OtfLensError):
        typer.secho(f"error [{exc.code}]: {exc.message}", fg="red", err=True)
        if exc.hint:
            typer.secho(f"hint: {exc.hint}", fg="yellow", err=True)
    else:
        typer.secho(f"error: {type(exc).__name__}: {exc}", fg="red", err=True)
    raise typer.Exit(1)


def _connection(db, name: str) -> Connection:
    init_db()
    row = db.scalar(select(Connection).where(Connection.name == name))
    if row is None:
        names = ", ".join(c.name for c in db.scalars(select(Connection)).all()) or "(none)"
        raise OtfLensError(f"Connection '{name}' not found", hint=f"Known connections: {names}")
    return row


def _table(db, connection: str, ident: str):
    from otflens.services import table_service
    from otflens.services.connections import to_profile
    from otflens.services.resolver import resolver_for

    row = _connection(db, connection)
    ct = table_service.get_table(row.id, to_profile(row), resolver_for(db), ident)
    return ct, table_service.make_table_ref(row.id, ident)


@connection_app.command("list")
def connection_list():
    """List connection profiles (secrets are never shown)."""
    try:
        init_db()
        from otflens.services.connections import public_view

        with session_scope() as db:
            _out([public_view(c) for c in db.scalars(select(Connection)).all()])
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@connection_app.command("test")
def connection_test(connection: ConnOpt, table: Annotated[str | None, typer.Option(help="Table ident/location to test with")] = None):
    """Run the five connectivity stages: catalog, storage, metadata, manifests, data files."""
    try:
        from otflens.services.connections import test_connection, to_profile
        from otflens.services.resolver import resolver_for

        with session_scope() as db:
            res = test_connection(to_profile(_connection(db, connection)), resolver_for(db), table=table)
        _out(res)
        raise typer.Exit(0 if res["ok"] else 2)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@catalog_app.command("list")
def catalog_list(connection: ConnOpt, namespace: Annotated[str | None, typer.Option(help="List tables of this namespace; omit to list namespaces")] = None):
    """List namespaces, or the tables of a namespace."""
    try:
        from otflens.services.connections import build_authorized_storage, build_catalog, to_profile
        from otflens.services.resolver import resolver_for

        with session_scope() as db:
            p = to_profile(_connection(db, connection))
            resolve = resolver_for(db)
            cat = build_catalog(p, resolve, build_authorized_storage(p, resolve))
            if cat is None:
                raise OtfLensError("This connection has no catalog", hint="Open tables by storage location.")
            if namespace:
                _out([{"ident": e.ident, "metadata_location": e.metadata_location} for e in cat.list_tables(namespace.split("."))])
            else:
                _out([".".join(n) for n in cat.list_namespaces()])
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@table_app.command("inspect")
def table_inspect(table: TableArg, connection: ConnOpt):
    """Table overview: format, version, schema, partition specs, refs, capabilities, counters."""
    try:
        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            h = ct.handle
            cur = h.md.current_snapshot
            _out({"table": h.table().model_dump(mode="json"),
                  "current_snapshot": None if cur is None else {"id": cur.snapshot_id, "summary": cur.summary, "manifest_list": cur.manifest_list}})
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@snapshot_app.command("list")
def snapshot_list(table: TableArg, connection: ConnOpt):
    """List snapshots (oldest first)."""
    try:
        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            _out([v.model_dump(mode="json") for v in ct.handle.list_versions()])
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@snapshot_app.command("diff")
def snapshot_diff_cmd(table: TableArg, connection: ConnOpt, from_id: Annotated[str, typer.Option("--from")], to_id: Annotated[str, typer.Option("--to")]):
    """Compare two snapshots."""
    try:
        from otflens.services.diff import snapshot_diff

        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            _out(snapshot_diff(ct.handle, from_id, to_id).model_dump(mode="json"))
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@files_app.command("list")
def files_list(table: TableArg, connection: ConnOpt, snapshot: Annotated[str | None, typer.Option(help="Snapshot id (default: current)")] = None,
               limit: int = 100, offset: int = 0, content_type: Annotated[list[str] | None, typer.Option()] = None,
               partition: Annotated[str | None, typer.Option()] = None, csv: Annotated[bool, typer.Option(help="Emit CSV for the whole snapshot")] = False):
    """List files of a snapshot (paginated) or export the complete inventory as CSV."""
    try:
        from otflens.formats.iceberg.index import FileFilter, row_to_fileref
        from otflens.services import exports

        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            flt = FileFilter(file_type=content_type, partition_contains=partition)
            if csv:
                for chunk in exports.files_csv(ct.handle, snapshot, flt):
                    sys.stdout.write(chunk)
                return
            snap = ct.handle.resolve_snapshot(snapshot)
            if snap is None:
                _out({"items": [], "total": 0})
                return
            rows, total = ct.handle.ensure_index().query_files(snap.snapshot_id, flt, offset=offset, limit=limit)
            _out({"total": total, "items": [row_to_fileref(r).model_dump(mode="json") for r in rows]})
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@diag_app.command("run")
def diagnostics_run(table: TableArg, connection: ConnOpt, snapshot: Annotated[str | None, typer.Option()] = None,
                    no_storage: Annotated[bool, typer.Option(help="Skip the storage listing comparison")] = False,
                    fail_on: Annotated[str | None, typer.Option(help="Exit 3 when a failed finding has at least this severity (critical|high|medium|low)")] = None):
    """Run all diagnostics and print the report (use --fail-on in CI)."""
    try:
        from otflens.services import resolver
        from otflens.services.diagnostics import run_diagnostics

        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            rep = run_diagnostics(ct.handle, ct.storage, thresholds=resolver.thresholds(db), scoring=resolver.scoring(db),
                                  snapshot_id=int(snapshot) if snapshot else None, include_storage=not no_storage).to_dict()
        _out(rep)
        if fail_on:
            order = ["critical", "high", "medium", "low"]
            cutoff = order.index(fail_on)
            if any(f["status"] == "fail" and f["severity"] in order[: cutoff + 1] for f in rep["findings"]):
                raise typer.Exit(3)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@report_app.command("export")
def report_export(table: TableArg, connection: ConnOpt, output: Annotated[Path, typer.Option("--output", "-o")], fmt: Annotated[str, typer.Option("--format")] = "html",
                  no_storage: bool = False):
    """Write a self-contained HTML or PDF report (or a metadata ZIP with --format zip)."""
    try:
        from otflens.services import exports, reports, resolver
        from otflens.services.diagnostics import run_diagnostics

        if fmt not in ("html", "pdf", "zip"):
            raise OtfLensError("format must be html, pdf or zip")
        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            if fmt == "zip":
                import shutil

                shutil.move(exports.metadata_zip(ct.handle), output)
            else:
                diag = run_diagnostics(ct.handle, ct.storage, thresholds=resolver.thresholds(db), scoring=resolver.scoring(db), include_storage=not no_storage).to_dict()
                data = reports.build_report_data(ct.handle, diagnostics=diag, include_storage=not no_storage)
                if fmt == "pdf":
                    output.write_bytes(reports.render_pdf(data))
                else:
                    output.write_text(reports.render_html(data), encoding="utf-8")
        typer.echo(f"wrote {output}")
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@golden_app.command("export")
def golden_export(table: TableArg, connection: ConnOpt, output: Annotated[Path, typer.Option("--output", "-o")]):
    """Export the sanitised golden metadata representation."""
    try:
        from otflens.services import exports

        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            output.write_text(json.dumps(exports.build_golden(ct.handle), indent=2), encoding="utf-8")
        typer.echo(f"wrote {output}")
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@golden_app.command("compare")
def golden_compare(table: TableArg, connection: ConnOpt, golden: Annotated[Path, typer.Option("--golden")], tolerance: float = 0.0):
    """Compare current metadata with a saved golden file; exit 1 on differences (CI regression)."""
    try:
        from otflens.services import exports

        with session_scope() as db:
            ct, _ = _table(db, connection, table)
            res = exports.compare_golden(json.loads(golden.read_text(encoding="utf-8")), exports.build_golden(ct.handle), tolerance=tolerance)
        _out(res)
        raise typer.Exit(0 if res["matches"] else 1)
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@user_app.command("unlock")
def user_unlock(username: Annotated[str, typer.Argument(help="Account to unlock")]):
    """Clear a sign-in lockout and the failed-attempt counter."""
    from otflens.db.models import User

    try:
        init_db()
        with session_scope() as db:
            u = db.scalar(select(User).where(User.username == username))
            if u is None:
                raise OtfLensError(f"User '{username}' not found")
            u.locked_until, u.failed_logins = None, 0
        typer.echo(f"Unlocked {username}.")
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@user_app.command("reset-password")
def user_reset_password(username: Annotated[str, typer.Argument(help="Local account")],
                        password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True, help="New password (min 10 chars, letters and digits)")]):
    """Set a new password for a local account and unlock it."""
    from otflens.auth.security import hash_password
    from otflens.db.models import User

    try:
        init_db()
        with session_scope() as db:
            u = db.scalar(select(User).where(User.username == username))
            if u is None or u.auth_source != "local":
                raise OtfLensError(f"Local user '{username}' not found")
            u.password_hash, u.locked_until, u.failed_logins, u.is_active = hash_password(password), None, 0, True
        typer.echo(f"Password for {username} updated and the account is unlocked.")
    except Exception as exc:  # noqa: BLE001
        _fail(exc)


@app.command("seed-demo")
def seed_demo(force: bool = False):
    """Generate demo Iceberg tables and the isolated demo connection."""
    from otflens.demo.seed import main

    raise typer.Exit(main(["--force"] if force else []))


@app.command("version")
def version():
    from otflens import __version__

    typer.echo(__version__)


if __name__ == "__main__":
    app()
