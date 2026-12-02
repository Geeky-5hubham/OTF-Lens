"""Cross-validate generated fixtures against the reference implementation (PyIceberg)."""

from __future__ import annotations

import pytest
from conftest import build_v2_table


@pytest.mark.parametrize("version", [1, 2])
def test_pyiceberg_reads_fixture(wh, version):
    from pyiceberg.table import StaticTable

    t = build_v2_table(wh, name=f"pyi{version}", version=version, plain_path=True)
    path = t.last_metadata_path
    table = StaticTable.from_metadata(path)
    assert table.metadata.format_version == version
    assert len(table.metadata.snapshots) == 2
    tasks = list(table.scan().plan_files())
    assert len(tasks) == 3
    assert sum(task.file.record_count for task in tasks) == 250
    arrow = table.scan().to_arrow()
    assert arrow.num_rows == 250
