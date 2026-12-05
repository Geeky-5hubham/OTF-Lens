"""Plugin contracts and registry. Core code depends only on these abstractions."""

from __future__ import annotations

import abc
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from otflens.domain.models import (
    DiagnosticFinding,
    FieldChange,
    FileRef,
    FileType,
    MetadataNode,
    Severity,
    Table,
    TableCapabilities,
    TableFormat,
    Version,
)

if TYPE_CHECKING:
    from otflens.storage.base import AuthorizedStorage


# ----------------------------------------------------------------------------- format plugin


@dataclass
class DetectionResult:
    format: TableFormat
    location: str
    metadata_location: str | None = None
    confidence: str = "high"
    notes: list[str] = field(default_factory=list)


class TableHandle(abc.ABC):
    """A loaded table of a specific format, exposed through format-neutral operations."""

    format: TableFormat

    @abc.abstractmethod
    def table(self) -> Table: ...

    @abc.abstractmethod
    def capabilities(self) -> TableCapabilities: ...

    @abc.abstractmethod
    def list_versions(self) -> list[Version]: ...

    @abc.abstractmethod
    def schema_history(self) -> list[FieldChange]: ...

    @abc.abstractmethod
    def list_files(self, version_id: str | None = None) -> Iterator[FileRef]: ...

    @abc.abstractmethod
    def logical_tree(self, node_id: str | None = None, *, offset: int = 0, limit: int = 200) -> list[MetadataNode]: ...

    @abc.abstractmethod
    def classify_path(self, path: str) -> FileType: ...

    @abc.abstractmethod
    def raw_metadata(self) -> dict[str, Any]: ...


class FormatPlugin(abc.ABC):
    format: TableFormat
    display_name: str
    status: str = "supported"  # supported | contract-only

    @abc.abstractmethod
    def detect(self, storage: AuthorizedStorage, location: str) -> DetectionResult | None: ...

    @abc.abstractmethod
    def load_table(self, storage: AuthorizedStorage, location: str, *, metadata_location: str | None = None,
                   ident: str | None = None) -> TableHandle: ...

    def capabilities_for(self, format_version: int) -> list[str]:
        return []


# ----------------------------------------------------------------------------- catalog plugin


@dataclass
class TableEntry:
    namespace: list[str]
    name: str
    metadata_location: str | None = None
    format_hint: TableFormat | None = None
    table_location: str | None = None

    @property
    def ident(self) -> str:
        return ".".join([*self.namespace, self.name])


class CatalogPlugin(abc.ABC):
    type: str
    display_name: str

    @abc.abstractmethod
    def list_namespaces(self, parent: list[str] | None = None) -> list[list[str]]: ...

    @abc.abstractmethod
    def list_tables(self, namespace: list[str]) -> list[TableEntry]: ...

    @abc.abstractmethod
    def resolve_table(self, ident: str) -> TableEntry: ...

    @abc.abstractmethod
    def test(self) -> dict[str, Any]: ...

    def close(self) -> None:  # pragma: no cover - optional
        return None


# ----------------------------------------------------------------------------- file reader plugin


class FileReaderPlugin(abc.ABC):
    name: str
    extensions: tuple[str, ...] = ()

    def can_read(self, path: str) -> bool:
        return path.lower().endswith(self.extensions)

    @abc.abstractmethod
    def inspect(self, storage: AuthorizedStorage, path: str, **options: Any) -> dict[str, Any]: ...


# ----------------------------------------------------------------------------- diagnostic plugin


@dataclass
class DiagnosticContext:
    handle: TableHandle
    storage: AuthorizedStorage | None
    thresholds: dict[str, Any]
    analysis: Any  # otflens.services.analysis.TableAnalysis (format-neutral aggregates)
    cancel: Any = None  # callable raising JobCancelled


class DiagnosticPlugin(abc.ABC):
    id: str
    title: str
    category: str
    default_severity: Severity = Severity.MEDIUM
    applicable_formats: tuple[TableFormat, ...] = (TableFormat.ICEBERG,)
    required_capabilities: tuple[str, ...] = ()  # entries of TableCapabilities.supports
    health_dimension: str = "metadata"  # metadata | layout | delete | statistics
    needs_storage: bool = False

    @abc.abstractmethod
    def run(self, ctx: DiagnosticContext) -> Iterable[DiagnosticFinding]: ...


# ----------------------------------------------------------------------------- registry


class PluginRegistry:
    def __init__(self) -> None:
        self.formats: dict[TableFormat, FormatPlugin] = {}
        self.catalogs: dict[str, type[CatalogPlugin]] = {}
        self.readers: list[FileReaderPlugin] = []
        self.diagnostics: dict[str, DiagnosticPlugin] = {}

    def register_format(self, plugin: FormatPlugin) -> None:
        self.formats[plugin.format] = plugin

    def register_catalog(self, type_: str, cls: type[CatalogPlugin]) -> None:
        self.catalogs[type_] = cls

    def register_reader(self, plugin: FileReaderPlugin) -> None:
        self.readers.append(plugin)

    def register_diagnostic(self, plugin: DiagnosticPlugin) -> None:
        self.diagnostics[plugin.id] = plugin

    def reader_for(self, path: str) -> FileReaderPlugin | None:
        return next((r for r in self.readers if r.can_read(path)), None)

    def detect(self, storage: AuthorizedStorage, location: str) -> DetectionResult | None:
        for plugin in self.formats.values():
            res = plugin.detect(storage, location)
            if res:
                return res
        return None


_registry: PluginRegistry | None = None


def get_registry() -> PluginRegistry:
    global _registry
    if _registry is None:
        _registry = PluginRegistry()
        from otflens.plugins.bootstrap import register_builtin_plugins

        register_builtin_plugins(_registry)
    return _registry
