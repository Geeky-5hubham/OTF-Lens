"""Catalog plugins: Iceberg REST, AWS Glue, and storage-scanning filesystem ("path-only") catalogs."""

from __future__ import annotations

from typing import Any

from otflens.domain.models import TableFormat
from otflens.errors import CatalogAuthError, CatalogError, NotFound, StorageError, ValidationFailed
from otflens.plugins.base import CatalogPlugin, PluginRegistry, TableEntry
from otflens.secure import redact_text, validate_outbound_url
from otflens.storage.base import AuthorizedStorage
from otflens.storage.paths import basename, join_uri


def _ns(parts: tuple[str, ...] | list[str]) -> list[str]:
    return list(parts)


def split_ident(ident: str) -> tuple[list[str], str]:
    parts = ident.split(".")
    if len(parts) < 2:
        raise ValidationFailed(f"Table identifier '{ident}' must be '<namespace>.<table>'")
    return parts[:-1], parts[-1]


class RestCatalogPlugin(CatalogPlugin):
    type = "rest"
    display_name = "Iceberg REST Catalog"

    def __init__(self, config: dict[str, Any], resolve):
        """``config`` keys: uri, warehouse, token_ref|credential_ref, oauth2_server_uri, scope, prefix, verify_ssl."""
        uri = config.get("uri")
        if not uri:
            raise ValidationFailed("REST catalog requires 'uri'")
        validate_outbound_url(uri, purpose="Catalog")
        props: dict[str, str] = {"uri": uri}
        for k_cfg, k_prop in (("warehouse", "warehouse"), ("scope", "scope"), ("oauth2_server_uri", "oauth2-server-uri"),
                              ("prefix", "prefix")):
            if config.get(k_cfg):
                props[k_prop] = str(config[k_cfg])
        if config.get("oauth2_server_uri"):
            validate_outbound_url(config["oauth2_server_uri"], purpose="OAuth2 server")
        if config.get("token_ref"):
            props["token"] = resolve(config["token_ref"])
        if config.get("credential_ref"):
            props["credential"] = resolve(config["credential_ref"])
        if config.get("verify_ssl") is False:
            props["ssl.verify"] = "false"
        self.uri = uri
        self.props = props
        self._catalog: Any = None

    @property
    def catalog(self):
        if self._catalog is None:
            from pyiceberg.catalog.rest import RestCatalog

            try:
                self._catalog = RestCatalog("otflens", **self.props)
            except Exception as exc:  # noqa: BLE001
                raise _map_rest_error(exc, self.uri) from exc
        return self._catalog

    def list_namespaces(self, parent=None):
        try:
            return [_ns(n) for n in self.catalog.list_namespaces(tuple(parent) if parent else ())]
        except Exception as exc:  # noqa: BLE001
            raise _map_rest_error(exc, self.uri) from exc

    def list_tables(self, namespace):
        try:
            return [TableEntry(namespace=_ns(t[:-1]), name=t[-1]) for t in self.catalog.list_tables(tuple(namespace))]
        except Exception as exc:  # noqa: BLE001
            raise _map_rest_error(exc, self.uri) from exc

    def resolve_table(self, ident: str) -> TableEntry:
        ns, name = split_ident(ident)
        try:
            t = self.catalog.load_table((*ns, name))
        except Exception as exc:  # noqa: BLE001
            raise _map_rest_error(exc, self.uri, ident) from exc
        return TableEntry(namespace=ns, name=name, metadata_location=t.metadata_location, format_hint=TableFormat.ICEBERG)

    def test(self) -> dict[str, Any]:
        namespaces = self.list_namespaces()
        return {"reachable": True, "authenticated": True, "namespaces_visible": len(namespaces), "uri": self.uri}


def _map_rest_error(exc: Exception, uri: str, ident: str | None = None) -> Exception:
    from pyiceberg import exceptions as pe

    name = type(exc).__name__
    if isinstance(exc, CatalogError | NotFound):
        return exc
    if isinstance(exc, ValidationFailed):
        return exc
    if isinstance(exc, pe.NoSuchTableError | pe.NoSuchNamespaceError | pe.NoSuchViewError):
        return NotFound(f"Not found in catalog: {ident or ''}".strip(), hint="Check the namespace/table name and catalog prefix.")
    if isinstance(exc, pe.UnauthorizedError | pe.OAuthError):
        return CatalogAuthError("Catalog authentication failed", hint="The bearer token / OAuth credential was rejected or has expired.")
    if isinstance(exc, pe.ForbiddenError):
        return CatalogAuthError("Catalog denied access (forbidden)", hint="Grant this principal read access to the namespace/table.")
    msg = str(exc).lower()
    if "connection" in msg or "max retries" in msg or "name or service" in msg or name in ("ConnectionError", "ConnectTimeout"):
        return CatalogError(f"Cannot reach the catalog endpoint {uri}", hint="Check the URL, network path, proxy and TLS settings.")
    if "404" in msg:
        return CatalogError("Catalog endpoint returned 404", hint="The URI is probably not an Iceberg REST catalog root (check the /v1 prefix and warehouse).")
    return CatalogError(f"Catalog request failed: {name}")


def glue_table_format(table: dict[str, Any]) -> TableFormat | None:
    """Open table format of a Glue table definition, from the parameters Spark, Athena and crawlers write; None for other table types."""
    params = {str(k).lower(): str(v).lower() for k, v in (table.get("Parameters") or {}).items()}
    if params.get("table_type") == "iceberg":
        return TableFormat.ICEBERG
    if params.get("table_type") == "delta" or params.get("spark.sql.sources.provider") == "delta":
        return TableFormat.DELTA
    if params.get("table_format") in ("delta", "deltalake"):  # written by Teradata CREATE DATALAKE ... TABLE FORMAT DELTALAKE
        return TableFormat.DELTA
    return None


class GlueCatalogPlugin(CatalogPlugin):
    type = "glue"
    display_name = "AWS Glue Data Catalog"

    def __init__(self, config: dict[str, Any], resolve):
        props: dict[str, str] = {}
        mapping = {"region": "glue.region", "profile": "glue.profile-name", "catalog_id": "glue.id", "endpoint": "glue.endpoint"}
        for k, p in mapping.items():
            if config.get(k):
                props[p] = str(config[k])
        if config.get("endpoint"):
            validate_outbound_url(config["endpoint"], purpose="Glue endpoint")
        if config.get("access_key_id_ref") and config.get("secret_access_key_ref"):
            props["glue.access-key-id"] = resolve(config["access_key_id_ref"])
            props["glue.secret-access-key"] = resolve(config["secret_access_key_ref"])
            if config.get("session_token_ref"):
                props["glue.session-token"] = resolve(config["session_token_ref"])
        if config.get("warehouse"):
            props["warehouse"] = config["warehouse"]
        self.props = props
        self._catalog: Any = None

    @property
    def catalog(self):
        if self._catalog is None:
            from pyiceberg.catalog.glue import GlueCatalog

            try:
                self._catalog = GlueCatalog("otflens", **self.props)
            except Exception as exc:  # noqa: BLE001
                raise _map_glue_error(exc) from exc
        return self._catalog

    def list_namespaces(self, parent=None):
        if parent:  # Glue databases are flat
            return []
        try:
            return [_ns(n) for n in self.catalog.list_namespaces()]
        except Exception as exc:  # noqa: BLE001
            raise _map_glue_error(exc) from exc

    def list_tables(self, namespace):
        if len(namespace) != 1:
            return []
        try:
            entries = []
            for page in self.catalog.glue.get_paginator("get_tables").paginate(DatabaseName=namespace[0]):
                for table in page.get("TableList", []):
                    fmt = glue_table_format(table)
                    if fmt is None:
                        continue  # plain Hive/Parquet tables are not open table formats
                    location = (table.get("StorageDescriptor") or {}).get("Location") if fmt == TableFormat.DELTA else None
                    entries.append(TableEntry(namespace=list(namespace), name=table["Name"], format_hint=fmt, table_location=location))
            return entries
        except Exception as exc:  # noqa: BLE001
            raise _map_glue_error(exc) from exc

    def resolve_table(self, ident: str) -> TableEntry:
        ns, name = split_ident(ident)
        try:
            if len(ns) != 1:
                raise NotFound(f"Not found in Glue: {ident}")
            glue_table = self.catalog.glue.get_table(DatabaseName=ns[0], Name=name)["Table"]
            if glue_table_format(glue_table) == TableFormat.DELTA:
                location = (glue_table.get("StorageDescriptor") or {}).get("Location")
                if not location:
                    raise CatalogError(f"Glue Delta table {ident} has no storage location")
                return TableEntry(namespace=ns, name=name, format_hint=TableFormat.DELTA, table_location=location)
            # Iceberg tables keep their current metadata file in the Glue parameters. Using it directly avoids pyiceberg reading
            # that file with its own S3 client, which does not get the connection's storage credentials.
            params = {str(k).lower(): v for k, v in (glue_table.get("Parameters") or {}).items()}
            if params.get("metadata_location"):
                return TableEntry(namespace=ns, name=name, metadata_location=str(params["metadata_location"]), format_hint=TableFormat.ICEBERG)
            t = self.catalog.load_table((*ns, name))
        except Exception as exc:  # noqa: BLE001
            raise _map_glue_error(exc, ident) from exc
        return TableEntry(namespace=ns, name=name, metadata_location=t.metadata_location, format_hint=TableFormat.ICEBERG)

    def test(self) -> dict[str, Any]:
        ns = self.list_namespaces()
        return {"reachable": True, "authenticated": True, "databases_visible": len(ns)}


def _map_glue_error(exc: Exception, ident: str | None = None) -> Exception:
    from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError
    from pyiceberg import exceptions as pe

    if isinstance(exc, CatalogError | NotFound):
        return exc
    if isinstance(exc, pe.NoSuchTableError | pe.NoSuchNamespaceError):
        return NotFound(f"Not found in Glue: {ident or ''}".strip())
    if isinstance(exc, NoCredentialsError):
        return CatalogAuthError("No AWS credentials available for Glue", hint="Configure keys, a profile, an IAM role, or run with an instance/pod role.")
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("ExpiredTokenException", "ExpiredToken"):
            return CatalogAuthError("AWS credentials have expired", hint="Refresh the temporary credentials / session token.")
        if code in ("AccessDeniedException", "AccessDenied", "UnauthorizedOperation"):
            return CatalogAuthError("Glue denied access", hint="Grant glue:GetDatabases, glue:GetTables and glue:GetTable to this identity.")
        if code == "EntityNotFoundException":
            return NotFound(f"Not found in Glue: {ident or ''}".strip())
        if code in ("UnrecognizedClientException", "InvalidSignatureException", "InvalidClientTokenId", "SignatureDoesNotMatch"):
            return CatalogAuthError("AWS credentials were rejected", hint="Verify the access key id / secret and region.")
        return CatalogError(f"Glue request failed ({code})")
    if isinstance(exc, EndpointConnectionError):
        return CatalogError("Cannot reach the Glue endpoint", hint="Check the region/endpoint and network access.")
    detail = redact_text(str(exc)).strip()[:300]
    return CatalogError(f"Glue request failed: {type(exc).__name__}" + (f": {detail}" if detail else ""))


class FilesystemCatalogPlugin(CatalogPlugin):
    """Scans a warehouse prefix laid out as <warehouse>/<namespace>/<table>/metadata/*.metadata.json (Hadoop-style)."""

    type = "filesystem"
    display_name = "Filesystem / path-only warehouse"

    def __init__(self, storage: AuthorizedStorage, warehouse: str):
        self.storage = storage
        self.warehouse = warehouse.rstrip("/")
        storage.allow(self.warehouse)

    def _is_table_dir(self, d: str) -> bool:
        from otflens.formats.iceberg.plugin import find_latest_metadata

        try:
            return find_latest_metadata(self.storage, d) is not None
        except StorageError:
            return False

    def _dir(self, namespace: list[str]) -> str:
        return join_uri(self.warehouse, *namespace) if namespace else self.warehouse

    def list_namespaces(self, parent=None):
        out: list[Any] = []
        for d in self.storage.list_dirs(self._dir(parent or [])):
            name = basename(d)
            if name in ("metadata", "data") or name.startswith("."):
                continue
            if not self._is_table_dir(d):
                out.append([*(parent or []), name])
        return out

    def list_tables(self, namespace):
        from otflens.formats.iceberg.plugin import find_latest_metadata

        out = []
        for d in self.storage.list_dirs(self._dir(namespace)):
            meta = find_latest_metadata(self.storage, d)
            if meta:
                out.append(TableEntry(namespace=namespace, name=basename(d), metadata_location=meta, format_hint=TableFormat.ICEBERG))
        return out

    def resolve_table(self, ident: str) -> TableEntry:
        from otflens.formats.iceberg.plugin import find_latest_metadata

        ns, name = split_ident(ident)
        d = join_uri(self._dir(ns), name)
        meta = find_latest_metadata(self.storage, d)
        if not meta:
            raise NotFound(f"No Iceberg table at {d}", hint="Check the namespace and table name; use the catalog browser to list available tables.")
        return TableEntry(namespace=ns, name=name, metadata_location=meta, format_hint=TableFormat.ICEBERG)

    def test(self) -> dict[str, Any]:
        info = self.storage.backend.check_access(self.warehouse)
        return {"reachable": True, "warehouse": self.warehouse, **info, "namespaces_visible": len(self.list_namespaces())}


def register_catalogs(reg: PluginRegistry) -> None:
    reg.register_catalog("rest", RestCatalogPlugin)  # type: ignore[arg-type]
    reg.register_catalog("glue", GlueCatalogPlugin)  # type: ignore[arg-type]
    reg.register_catalog("filesystem", FilesystemCatalogPlugin)  # type: ignore[arg-type]
