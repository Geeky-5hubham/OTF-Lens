from __future__ import annotations

from conftest import build_v2_table, load_handle

from otflens.services import storage_tree as st


def _roles(h):
    idx = h.ensure_index()
    return {r["path"].rsplit("/", 1)[-1]: r["role"] for r in idx.rows("SELECT path, role FROM paths")}


def test_orphan_missing_historical_classification(wh):
    t = build_v2_table(wh, name="cls")
    orphan = t.add_orphan("data/stray-0001.parquet")
    victim = t.live_data_files()[0]["file_path"]
    removed = t.live_data_files()[1]["file_path"]
    t.commit("delete", remove=[removed])  # removed file stays referenced by the older snapshot
    t.remove_physical(victim)
    h, storage = load_handle(wh, t)
    info = st.ensure_paths(h, storage, orphan_grace_ms=0)
    assert info["listed"]
    roles = _roles(h)
    assert roles["stray-0001.parquet"] == "orphan"
    assert roles[victim.rsplit("/", 1)[-1]] == "missing"
    assert roles[removed.rsplit("/", 1)[-1]] == "historical"  # not an orphan: retained snapshot still references it
    assert "live" in roles.values() and "metadata_file" in roles.values()
    assert orphan.endswith("stray-0001.parquet")


def test_metadata_only_mode_without_listing(wh):
    t = build_v2_table(wh, name="nolist")
    h, storage = load_handle(wh, t)
    info = st.build_paths(h, storage, list_storage=False)
    assert not info["listed"]
    roles = set(_roles(h).values())
    assert "orphan" not in roles and "missing" not in roles
    page = st.list_children(h, mode="metadata", limit=50)
    assert page["nodes"]


def test_tree_pagination_and_filters(wh):
    t = build_v2_table(wh, name="tree")
    h, storage = load_handle(wh, t)
    st.ensure_paths(h, storage)
    top = st.list_children(h, mode="compare")
    names = {n["name"] for n in top["nodes"]}
    assert {"data", "metadata"} <= names
    data = next(n for n in top["nodes"] if n["name"] == "data")
    assert data["file_count"] == 3 and data["live"] == 3
    sub = st.list_children(h, directory=data["path"], limit=1)
    assert sub["total"] == 2 and len(sub["nodes"]) == 1  # region=EU / region=US folders, paginated
    only_live = st.list_children(h, directory=data["path"] + "/region=EU", role="live")
    assert all(n["role"] == "live" for n in only_live["nodes"])
    tm = st.treemap(h, depth=2)
    assert tm["files"] > 0 and tm["children"]


def test_outside_location_reference(wh, tmp_path):
    t = build_v2_table(wh, name="outside")
    ext_dir = wh / "external"
    ext_dir.mkdir()
    from datetime import date

    from conftest import make_rows

    from otflens.demo.fixtures import DataFileSpec

    spec = DataFileSpec(make_rows(5000, 3, "EU", date(2026, 11, 9)), {"region": "EU"})
    df = t.write_data_file(spec)
    # relocate file outside of the table location, as metadata may legitimately reference it
    import shutil

    from otflens.storage.paths import local_path_from_uri, local_to_uri

    ext = ext_dir / "ext.parquet"
    shutil.move(local_path_from_uri(df["file_path"]), ext)
    df["file_path"] = local_to_uri(str(ext))
    t.commit("append", add=[df])
    h, storage = load_handle(wh, t)
    st.ensure_paths(h, storage)
    s = st.summary(h)
    assert s["by_role"]["outside_location"]["files"] == 1
    assert s["outside_location_examples"][0].endswith("ext.parquet")
