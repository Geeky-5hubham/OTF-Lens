"""Registers the built-in plugins."""

from __future__ import annotations

from otflens.plugins.base import PluginRegistry


def register_builtin_plugins(reg: PluginRegistry) -> None:
    from otflens.formats.iceberg.plugin import IcebergPlugin
    from otflens.readers.parquet import ParquetReader
    from otflens.readers.puffin import PuffinReader

    reg.register_format(IcebergPlugin())
    from otflens.formats.delta import DeltaPlugin
    from otflens.formats.hudi import HudiPlugin

    reg.register_format(DeltaPlugin())
    reg.register_format(HudiPlugin())
    reg.register_reader(ParquetReader())
    reg.register_reader(PuffinReader())

    from otflens.catalogs import register_catalogs

    register_catalogs(reg)

    from otflens.services.diagnostics import register_diagnostics

    register_diagnostics(reg)
