import logging

import typer

from .core.runner import list_adapters, load_adapter, run

app = typer.Typer(help="crawlkit: run niche adapters on a shared crawling core.")


@app.command("list")
def list_cmd():
    """List available adapters."""
    for n in list_adapters():
        typer.echo(n)


@app.command("run")
def run_cmd(adapter: str, data_dir: str = "data", max_pages: int = 50,
            verbose: bool = False):
    """Run one adapter, e.g. `crawlkit run rss_news`."""
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    stats = run(load_adapter(adapter), data_dir=data_dir, max_pages=max_pages)
    typer.echo(dict(stats))


if __name__ == "__main__":
    app()
