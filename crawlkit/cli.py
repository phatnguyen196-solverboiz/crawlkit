"""crawlkit command line."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import typer

from . import __version__, scaffold
from .core.config import BUILTIN_DIR, CONFIG_NAME, Config, discover, load, load_config
from .core.runner import reparse, run

app = typer.Typer(help="crawlkit: niche adapters on a shared, polite crawling core.",
                  no_args_is_help=True, add_completion=False, rich_markup_mode=None)
CFG: Config = Config()


def _version(v: bool):
    if v:
        typer.echo(f"crawlkit {__version__}")
        raise typer.Exit()


@app.callback()
def main(data_dir: str = typer.Option(None, "--data-dir", "-d", envvar="CRAWLKIT_DATA_DIR",
                                      help="Override data directory."),
         version: bool = typer.Option(False, "--version", callback=_version, is_eager=True)):
    """Run inside a project folder (one with crawlkit.yaml) or anywhere for bundled adapters."""
    global CFG
    CFG = load_config()
    if data_dir:
        CFG.data_dir = str(Path(data_dir).resolve())


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%H:%M:%S")
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def _load(name: str):
    try:
        return load(name, CFG)
    except KeyError as e:
        raise typer.BadParameter(str(e.args[0])) from None


# ---------------- project ----------------
@app.command("init")
def init_cmd(path: str = typer.Argument(".", help="Project folder to create/fill."),
             name: str = typer.Option("my_niche", help="Name of the first adapter."),
             github: bool = typer.Option(True, help="Add a scheduled GitHub Actions crawl.")):
    """Create a crawlkit project: config, a first adapter, .gitignore, scheduled workflow."""
    root = Path(path).resolve()
    files = {
        CONFIG_NAME: scaffold.CONFIG.format(first=name),
        ".gitignore": scaffold.GITIGNORE,
        "README.md": scaffold.README.format(project=root.name, repo=scaffold.REPO, first=name),
        f"adapters/{name}.yaml": scaffold.YAML_ADAPTER.format(name=name),
    }
    if github:
        install = f'pip install "crawlkit[analytics] @ git+{scaffold.REPO}"'
        files[".github/workflows/crawl.yml"] = scaffold.WORKFLOW.format(install=install)
    for rel, text in files.items():
        p = root / rel
        if p.exists():
            typer.echo(f"skip   {rel} (exists)")
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8")
        typer.echo(f"create {rel}")
    typer.echo(f"\nNext:\n  cd {path}\n  crawlkit try {name}\n  crawlkit run")


@app.command("new")
def new_cmd(name: str, py: bool = typer.Option(False, "--py", help="Python adapter, not YAML")):
    """Add an adapter to this project's adapters/ folder."""
    if name in discover(CFG) and not (CFG.adapters_path / f"{name}.yaml").exists():
        typer.echo(f"note: {name!r} shadows a bundled adapter")
    d = CFG.adapters_path
    d.mkdir(parents=True, exist_ok=True)
    if py:
        p = d / f"{name}.py"
        cls = "".join(w.title() for w in name.split("_"))
        text = scaffold.PY_ADAPTER.format(name=name, cls=cls)
    else:
        p = d / f"{name}.yaml"
        text = scaffold.YAML_ADAPTER.format(name=name)
    if p.exists():
        raise typer.BadParameter(f"{p} already exists")
    p.write_text(text, "utf-8")
    typer.echo(f"created {p}\nnext: crawlkit try {name}")


@app.command("list")
def list_cmd():
    """List adapters (project, CRAWLKIT_ADAPTERS, bundled)."""
    for n, where in discover(CFG).items():
        if isinstance(where, str) and where.startswith("plugin:"):
            origin = "plugin"
        elif isinstance(where, str):
            origin = "bundled"
        else:
            origin = "bundled" if BUILTIN_DIR in where.parents else "project"
        try:
            desc = load(n, CFG).description
        except Exception as e:  # show broken adapters instead of crashing
            desc = f"ERROR: {e}"
        typer.echo(f"{n:<14} {origin:<8} {desc}")


# ---------------- crawling ----------------
@app.command("try")
def try_cmd(adapter: str,
            url: str = typer.Option(None, help="Fetch this URL instead of the first seed."),
            file: Path = typer.Option(None, help="Parse a saved local file (no network)."),
            show: int = typer.Option(3, help="Records to print.")):
    """Dry run for tuning an adapter: fetch ONE page, parse, report. Nothing is stored."""
    from .core.adapter import RawResponse
    from .core.fetcher import make_fetcher

    _setup_logging(False)
    a = _load(adapter)
    if file:
        raw = RawResponse(url or file.as_uri(), 200, file.read_bytes())
    else:
        target = url or a.seeds()[0]
        f = make_fetcher(a)
        try:
            raw = f.fetch(target)
        finally:
            f.close()
    typer.echo(f"fetched {raw.url}  status={raw.status}  {len(raw.content):,} bytes")
    records = a.parse(raw)
    good, bad = [], []
    for r in records:
        try:
            good.append(a.schema.model_validate(r if isinstance(r, dict) else r.model_dump()))
        except Exception as e:
            bad.append(str(e).splitlines()[0])
    typer.echo(f"records: {len(records)} parsed, {len(good)} valid, {len(bad)} invalid")
    for b in bad[:3]:
        typer.echo(f"  invalid: {b}")
    if good:
        fields = list(type(good[0]).model_fields)
        empty = {k: sum(getattr(g, k) in (None, "", []) for g in good) for k in fields}
        typer.echo("empty-value rate per field (high = selector probably wrong):")
        for k, n in empty.items():
            bar = "#" * round(20 * n / len(good))
            typer.echo(f"  {k:<16} {n:>4}/{len(good):<4} {bar}")
        keys = [a.key(g) for g in good]
        if len(set(keys)) < len(keys):
            typer.echo(f"WARNING: {len(keys) - len(set(keys))} duplicate keys -> refine `key`")
        for g in good[:show]:
            typer.echo(json.dumps(g.model_dump(mode="json"), ensure_ascii=False, indent=2))
    nxt = a.next_links(raw)
    typer.echo(f"next links: {len(nxt)}" + (f"  e.g. {nxt[0]}" if nxt else ""))


@app.command("run")
def run_cmd(adapters: list[str] = typer.Argument(None, help="Names or .yaml/.py paths. "
                                                 "Default: `run:` list in crawlkit.yaml"),
            all_: bool = typer.Option(False, "--all", help="Run every adapter."),
            max_pages: int = typer.Option(None, help="Override adapter.max_pages."),
            no_raw: bool = typer.Option(False, "--no-raw", help="Do not keep raw pages."),
            resume: bool = typer.Option(False, "--resume", help="Continue an interrupted run "
                                        "from its last checkpoint (written every 25 pages)."),
            verbose: bool = typer.Option(False, "-v")):
    """Crawl and store new/changed records. Exit code 1 if any adapter failed."""
    _setup_logging(verbose)
    names = list(discover(CFG)) if all_ else (adapters or CFG.run)
    if not names:
        raise typer.BadParameter("give adapter names, --all, or set `run:` in crawlkit.yaml")
    failed = 0
    for n in names:
        res = run(_load(n), data_dir=str(CFG.data_path), max_pages=max_pages,
                  keep_raw=not no_raw, resume=resume,
                  checkpoint_every=25 if resume else 0)
        typer.echo(f"{'OK ' if res.ok else 'ERR'} {n:<14} {res.duration_s:6.1f}s  "
                   f"{dict(res.stats)}")
        for e in res.errors[:3]:
            typer.echo(f"     - {e}")
        failed += not res.ok
    typer.echo(f"data: {CFG.data_path}")
    raise typer.Exit(1 if failed else 0)


@app.command("reparse")
def reparse_cmd(adapter: str, dt: str = typer.Option(None, help="Only this day YYYY-MM-DD")):
    """Re-run the parser over stored raw pages (after fixing it) -> data/reparsed/."""
    _setup_logging(False)
    res = reparse(_load(adapter), data_dir=str(CFG.data_path), dt=dt)
    typer.echo(f"{adapter}: {dict(res.stats)}")


# ---------------- inspecting ----------------
@app.command("status")
def status_cmd(last: int = typer.Option(1, help="Runs per adapter")):
    """Latest runs of every adapter."""
    runs = CFG.data_path / "runs"
    if not runs.exists():
        typer.echo(f"no runs yet in {CFG.data_path}")
        return
    keys = ("pages", "new", "changed", "unchanged", "removed", "fetch_failed",
            "parse_failed", "invalid")
    for f in sorted(runs.glob("*.jsonl")):
        for line in f.read_text("utf-8").splitlines()[-last:]:
            r = json.loads(line)
            stats = " ".join(f"{k}={r[k]}" for k in keys if r.get(k))
            typer.echo(f"{'OK ' if r['ok'] else 'ERR'} {r['adapter']:<14} {r['ts']}  "
                       f"{r['duration_s']}s  {stats}")


@app.command("query")
def query_cmd(sql: str, csv: Path = typer.Option(None, help="Write result to CSV.")):
    """SQL over the data (DuckDB). Views: <adapter> (latest), <adapter>_history (all changes).

    Example: crawlkit query "select currency, sell from vcb_fx order by sell desc"
    """
    from .core.analytics import query

    rel = query(sql, CFG.data_path)
    if csv:
        rel.write_csv(str(csv))
        typer.echo(f"wrote {csv}")
    else:
        rel.show(max_rows=50)


@app.command("export")
def export_cmd(out: str = typer.Option(None, help="Output dir (default data/export)")):
    """Export latest + history of every adapter to Parquet."""
    from .core.analytics import export

    for p in export(CFG.data_path, out):
        typer.echo(p)


if __name__ == "__main__":
    app()
