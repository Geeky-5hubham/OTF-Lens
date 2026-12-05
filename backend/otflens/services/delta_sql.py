"""SQL templates for Delta Lake tables (Apache Spark, Trino and Teradata).

OTF Lens never executes these templates. Teradata templates require verification against the target deployment.
"""

from __future__ import annotations

import time
from typing import Any

from otflens.errors import ValidationFailed
from otflens.formats.delta import DeltaTableHandle
from otflens.services.sqlgen import quote_ident

ENGINES = ("spark", "trino", "teradata")
TRINO_TABLE = "<catalog>.<schema>.<table>"


def _timestamp(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ms / 1000)) + f".{ms % 1000:03d}"


def _is_location(ident: str) -> bool:
    return "/" in ident or "://" in ident


def generate(handle: DeltaTableHandle, engine: str, version: str | int | None = None, *, datalake: str | None = None) -> dict[str, Any]:
    engine = engine.lower()
    if engine not in ENGINES:
        raise ValidationFailed(f"Unsupported engine '{engine}'", hint=f"Use one of {', '.join(ENGINES)}")
    if datalake is not None:
        if engine != "teradata":
            raise ValidationFailed("The datalake name is only supported for Teradata SQL")
        if not datalake.strip() or len(datalake) > 128:
            raise ValidationFailed("DATALAKE name must be between 1 and 128 characters")
        datalake = datalake.strip()
    v = handle.resolve_version(version)
    ts = next((x.timestamp_ms for x in handle.versions if x.version_id == str(v)), 0)
    cfg = handle.config_at(handle.latest_version)
    features = set(handle.protocol.get("readerFeatures") or []) | set(handle.protocol.get("writerFeatures") or [])
    has_dv = "deletionVectors" in features
    cdf = cfg.get("delta.enableChangeDataFeed", "false").lower() == "true"
    parts = handle.partition_columns[-1]
    ident = handle.ident
    out: list[dict[str, Any]] = []

    def add(id_: str, title: str, sql: str, *, notes: str | None = None, destructive: bool = False) -> None:
        out.append({"id": id_, "title": title, "sql": sql, "notes": notes, "destructive": destructive})

    if engine == "spark":
        t = f"delta.`{handle.location}`" if _is_location(ident) else ident
        tick = "table_changes('" + (handle.location if _is_location(ident) else ident) + "', " + f"{max(v - 1, handle.first_version)}, {v})"
        add("read", "Read the current table", f"SELECT * FROM {t} LIMIT 100")
        add("version", f"Read version {v}", f"SELECT * FROM {t} VERSION AS OF {v}", notes="Fails if the files of that version were removed by VACUUM.")
        add("timestamp", f"Read as of version {v}'s commit time", f"SELECT * FROM {t} TIMESTAMP AS OF '{_timestamp(ts)}'", notes="Session time zone applies to the literal.")
        add("history", "Commit history", f"DESCRIBE HISTORY {t}")
        add("detail", "Table detail (size, files, properties)", f"DESCRIBE DETAIL {t}")
        add("properties", "Table properties", f"SHOW TBLPROPERTIES {t}")
        add("files", "Rows per data file", f"SELECT input_file_name() AS file, count(*) AS rows FROM {t} GROUP BY 1 ORDER BY 2 DESC",
            notes="Reads the data; use a filter on large tables.")
        add("optimize", "Compact small files", f"OPTIMIZE {t}" + (f" WHERE {parts[0]} = '<value>'" if parts else ""),
            notes="Rewrites data files; run during a quiet period. See the OPTIMIZE planner for a simulation.")
        add("vacuum-dry", "Preview files VACUUM would delete", f"VACUUM {t} RETAIN 168 HOURS DRY RUN", notes="Lists files only; nothing is deleted.")
        if has_dv:
            add("purge", "Rewrite files to apply deletion vectors", f"REORG TABLE {t} APPLY (PURGE)", notes="Rewrites files that carry deletion vectors.")
        add("changes", "Row-level changes between versions", f"SELECT * FROM {tick}",
            notes="Requires delta.enableChangeDataFeed=true." + ("" if cdf else " It is not enabled on this table, so this will fail."))
        add("restore", f"Restore the table to version {v}", f"RESTORE TABLE {t} TO VERSION AS OF {v}", destructive=True,
            notes="Writes a new commit that changes the table. Only run after review.")
    elif engine == "trino":
        t = TRINO_TABLE
        parts_q = TRINO_TABLE.rsplit(".", 1)[0]
        add("read", "Read the current table", f"SELECT * FROM {t} LIMIT 100", notes="Replace the placeholders with your catalog, schema and table.")
        add("version", f"Read version {v}", f"SELECT * FROM {t} FOR VERSION AS OF {v}", notes="Fails if the files of that version were removed by VACUUM.")
        add("timestamp", f"Read as of version {v}'s commit time", f"SELECT * FROM {t} FOR TIMESTAMP AS OF TIMESTAMP '{_timestamp(ts)} UTC'")
        add("history", "Commit history", f'SELECT * FROM {parts_q}."<table>$history" ORDER BY version DESC')
        add("properties", "Table properties", f'SELECT * FROM {parts_q}."<table>$properties"')
        add("files", "Rows per data file", f'SELECT "$path" AS file, count(*) AS rows FROM {t} GROUP BY 1 ORDER BY 2 DESC', notes="Reads the data; use a filter on large tables.")
        add("optimize", "Compact small files", f"ALTER TABLE {t} EXECUTE optimize(file_size_threshold => '128MB')", notes="Rewrites data files; run during a quiet period.")
        add("vacuum", "Remove unreferenced files", "CALL <catalog>.system.vacuum('<schema>', '<table>', '7d')", destructive=True,
            notes="Deletes files and ends time travel to versions that used them. Trino has no dry-run; compare with the VACUUM planner first.")
    else:
        # A Glue connection does not identify the corresponding Teradata DATALAKE object.
        parts_of_ident = ident.split(".") if not _is_location(ident) else []
        if len(parts_of_ident) == 2 and all(parts_of_ident):
            db, table = (quote_ident(part, "double") for part in parts_of_ident)
        else:
            db, table = "<database>", "<table>"
        lake = quote_ident(datalake, "double") if datalake is not None else "<datalake>"
        t = f"{lake}.{db}.{table}"
        add("read", "Read the current table", f"SELECT TOP 100 * FROM {t};")
        add("count", "Count current rows", f"SELECT COUNT(*) AS row_count FROM {t};", notes="May scan the table.")
        add("version", f"Read Delta version {v}", f"SELECT TOP 100 * FROM {t} FOR SNAPSHOT AS OF '{v}';",
            notes="Version-based time travel requires a Teradata release that supports Delta snapshots and the historical data files to remain available. SELECT only.")
        add("filter", "Read matching rows", f"SELECT * FROM {t} WHERE <condition>;",
            notes="Replace the condition before running; use a selective predicate for large tables.")
        add("group", "Count rows by column", f"SELECT <column>, COUNT(*) AS row_count FROM {t} GROUP BY <column>;",
            notes="Replace the column placeholder. May scan the table.")
        add("explain", "Explain a query", f"EXPLAIN SELECT * FROM {t} WHERE <condition>;",
            notes="Replace the condition before running.")
        add("show-table", "Show table definition", f"SHOW TABLE {t};",
            notes="Availability and output for DATALAKE tables depend on your Teradata release.")
        add("insert", "Insert a row", f"INSERT INTO {t} (<column>) VALUES (<value>);", destructive=True,
            notes="Replace the column and value placeholders. This writes data to the table.")
        add("update", "Update matching rows", f"UPDATE {t} SET <column> = <value> WHERE <condition>;", destructive=True,
            notes="Replace the placeholders and review the condition before running. This changes data.")
        add("delete", "Delete matching rows", f"DELETE FROM {t} WHERE <condition>;", destructive=True,
            notes="Replace and review the condition. A DELETE may rewrite files instead of creating a deletion vector; behavior depends on your Teradata release and table configuration.")
        lake_note = ("Replace <datalake> with your Teradata DATALAKE object name. " if datalake is None
                     else "Confirm the supplied DATALAKE name references this table. ")
        return {"engine": engine, "version": str(v), "table": ident, "templates": out,
                "disclaimer": "Teradata examples are unverified on your deployment. Only the version time-travel template uses the selected version; other templates operate on the current table. "
                              + lake_note + "Replace any other placeholders; a Glue connection name is not necessarily a DATALAKE name. "
                              "Confirm Delta Lake write and feature support for your Teradata release before running. Timestamp-based Delta time travel is not included because support is not confirmed. OTF Lens never executes SQL."}
    return {"engine": engine, "version": str(v), "table": handle.ident, "templates": out,
            "disclaimer": "Templates use documented Delta Lake syntax for the selected engine; they are not executed or verified by OTF Lens. Confirm names, versions and settings first."}
