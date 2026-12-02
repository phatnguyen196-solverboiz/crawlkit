from typer.testing import CliRunner

from crawlkit.cli import app
from crawlkit.core.config import discover, load, load_config

runner = CliRunner()
HTML = """<html><article class="product_pod"><h3><a href="b1.html" title="Book 1">B</a></h3>
<p class="price_color">£10.50</p></article>
<article class="product_pod"><h3><a href="b2.html" title="Book 2">B</a></h3>
<p class="price_color"></p></article></html>"""


def test_init_new_list_try(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = runner.invoke(app, ["init", ".", "--name", "rooms"])
    assert r.exit_code == 0, r.output
    for f in ("crawlkit.yaml", ".gitignore", "adapters/rooms.yaml",
              ".github/workflows/crawl.yml", "README.md"):
        assert (tmp_path / f).exists(), f
    assert load_config().run == ["rooms"]

    assert runner.invoke(app, ["new", "shop", "--py"]).exit_code == 0
    out = runner.invoke(app, ["list"]).output
    assert "rooms" in out and "shop" in out and "project" in out and "ERROR" not in out

    page = tmp_path / "page.html"
    page.write_text(HTML, "utf-8")
    r = runner.invoke(app, ["try", "rooms", "--file", str(page),
                            "--url", "https://books.toscrape.com/catalogue/page-1.html"])
    assert r.exit_code == 0, r.output
    assert "2 parsed, 2 valid" in r.output
    assert "price" in r.output and "1/2" in r.output  # one empty price reported
    assert "https://books.toscrape.com/catalogue/b1.html" in r.output


def test_project_adapter_overrides_bundled(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "adapters").mkdir()
    (tmp_path / "adapters" / "books.yaml").write_text(
        "name: books\ndescription: mine\nseeds: [http://x]\nitems: a\n"
        "fields: {t: {css: ''}}\n", "utf-8")
    assert load("books").description == "mine"
    assert "weather" in discover()  # bundled still visible


def test_version():
    r = runner.invoke(app, ["--version"])
    assert r.exit_code == 0 and "crawlkit" in r.output
