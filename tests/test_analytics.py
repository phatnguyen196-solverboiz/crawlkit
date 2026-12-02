import json

import pytest

duckdb = pytest.importorskip("duckdb")

from crawlkit.core.analytics import export, query  # noqa: E402


def _write(tmp_path, rows):
    d = tmp_path / "records" / "fx" / "dt=2026-12-02"
    d.mkdir(parents=True)
    (d / "part-1.jsonl").write_text("\n".join(json.dumps(r) for r in rows), "utf-8")


def test_latest_view_and_history(tmp_path):
    _write(tmp_path, [
        {"_key": "USD", "_status": "new", "_scraped_at": "2026-12-02T01:00:00", "sell": 1.0},
        {"_key": "USD", "_status": "changed", "_scraped_at": "2026-12-02T02:00:00", "sell": 2.0},
        {"_key": "EUR", "_status": "new", "_scraped_at": "2026-12-02T01:00:00", "sell": 3.0},
        {"_key": "EUR", "_status": "removed", "_scraped_at": "2026-12-02T03:00:00"},
    ])
    assert query("select _key, sell from fx", tmp_path).fetchall() == [("USD", 2.0)]
    assert query("select count(*) from fx_history", tmp_path).fetchall()[0][0] == 4
    paths = export(tmp_path)
    assert {p.name for p in paths} == {"fx.parquet", "fx_history.parquet"}
