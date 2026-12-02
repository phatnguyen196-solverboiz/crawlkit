"""SQL over the crawl history with DuckDB (optional extra: `pip install crawlkit[analytics]`).

For each adapter two views are created:
    <adapter>_history  every new / changed / removed row ever recorded
    <adapter>          latest version of each key that is still alive
"""
from __future__ import annotations

from pathlib import Path


def _duckdb():
    try:
        import duckdb
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("DuckDB not installed: pip install 'crawlkit[analytics]'") from e
    return duckdb


def adapters_with_data(data_dir: str | Path) -> list[str]:
    root = Path(data_dir) / "records"
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.exists() else []


def connect(data_dir: str | Path = "data"):
    duckdb = _duckdb()
    con = duckdb.connect()
    for name in adapters_with_data(data_dir):
        glob = (Path(data_dir) / "records" / name / "**" / "*.jsonl").as_posix()
        if not list((Path(data_dir) / "records" / name).rglob("*.jsonl")):
            continue
        con.execute(f"""
            CREATE VIEW "{name}_history" AS
            SELECT * FROM read_json_auto('{glob}', format='newline_delimited',
                                         union_by_name=true, hive_partitioning=true)""")
        con.execute(f"""
            CREATE VIEW "{name}" AS
            SELECT * EXCLUDE (_rn) FROM (
              SELECT *, row_number() OVER (PARTITION BY _key ORDER BY _scraped_at DESC) AS _rn
              FROM "{name}_history")
            WHERE _rn = 1 AND _status <> 'removed'""")
    return con


def query(sql: str, data_dir: str | Path = "data"):
    return connect(data_dir).sql(sql)


def export(data_dir: str | Path = "data", out_dir: str | Path | None = None) -> list[Path]:
    out = Path(out_dir or Path(data_dir) / "export")
    out.mkdir(parents=True, exist_ok=True)
    con = connect(data_dir)
    written = []
    for name in adapters_with_data(data_dir):
        for view in (name, f"{name}_history"):
            p = out / f"{view}.parquet"
            con.execute(f"""COPY (SELECT * FROM "{view}") TO '{p.as_posix()}' (FORMAT parquet)""")
            written.append(p)
    return written
