# crawlkit

A lightweight, adapter-based web crawler and scraper. Reuse the same core for each use case, with either a YAML configuration file (no code required) or a small Python class.

Every adapter comes with:
- **Polite fetching**: Respects `robots.txt` and applies per-host rate limits, retry backoff, and `Retry-After`. Supports an optional proxy (`CRAWLKIT_PROXY`) and Playwright (`render: true`) for dynamic pages.
- **Raw-first storage**: Saves gzip-compressed source responses (`raw/`) and a manifest. When a site changes its HTML or you fix a parser, run `crawlkit reparse` instead of fetching the pages again.
- **Change history (CDC / SCD2)**: Identifies `new`, `changed`, `unchanged` and `removed` records. Only a run that finishes without errors can mark records as removed. Use `volatile_fields` to ignore fields such as incidental timestamps when detecting changes.
- **Queries and exports**: Use SQL in DuckDB to query the latest data (`<adapter>`) or the full history (`<adapter>_history`), or export to Parquet.
- **Automated operation**: Logs each run, sends Telegram alerts on failures, and uses GitHub Actions to save data to the orphan `data` branch so `main` contains only code.

```mermaid
flowchart LR
  S["Seeds / Pagination"] --> F["Fetcher (httpx / Playwright)<br/>robots.txt · rate-limit · retry"]
  F --> R["Raw Store (.bin.gz + manifest)"]
  R --> P["Adapter (YAML / Python)<br/>parse + Pydantic validate"]
  P --> D["Change Detector<br/>new · changed · removed"]
  D --> O["JSONL History + State"]
  O --> Q["DuckDB SQL / Parquet Export"]
```

---

## Installation

```bash
# Install directly from GitHub, with DuckDB for queries and Parquet export
pip install "crawlkit[analytics] @ git+https://github.com/phatnguyen196-solverboiz/crawlkit"

# For pages that need JavaScript rendering, install Playwright support
pip install "crawlkit[browser] @ git+https://github.com/phatnguyen196-solverboiz/crawlkit"
playwright install chromium

# For local development
git clone https://github.com/phatnguyen196-solverboiz/crawlkit
cd crawlkit
pip install -e ".[dev]"
```

Or use Docker and mount the project directory at `/work`:

```bash
docker build -t crawlkit .
docker run --rm -v "$PWD:/work" crawlkit run
```

---

## Start a new project in three minutes

You don't need to change the `crawlkit` source. Create a separate project directory for your use case:

```bash
# 1. Initialize the project (creates crawlkit.yaml, adapters/, .gitignore and a GitHub Actions workflow)
crawlkit init my-price-tracker --name phong_tro
cd my-price-tracker

# 2. Edit adapters/phong_tro.yaml and try one page without saving data
#    Use the parsed records and the share of empty fields to refine your selectors
crawlkit try phong_tro

# 3. Run the crawl (reads the `run:` list from crawlkit.yaml)
crawlkit run

# 4. Check status, query the data with SQL, or export it to Parquet
crawlkit status
crawlkit query "select * from phong_tro limit 10"
crawlkit export
```

For logic that goes beyond YAML, such as multistep API calls, authentication, or custom calculations, create a Python adapter:

```bash
crawlkit new my_api --py
```

---

## Two ways to write an adapter

### Option 1: YAML, no code required (`adapters/books.yaml`)

YAML adapters support `html`, `json`, and `xml`; pagination (`pages: [1, 5]` or `next:`); type conversion (`str`, `int`, `float`, `bool`, and `vnd` for Vietnamese dong amounts such as `"3.500.000 đ"`); and `regex`, `map`, `page_fields`, and `volatile`.

```yaml
name: books
description: Book catalogue sandbox - prices, ratings, stock.
format: html
seeds:
  - https://books.toscrape.com/catalogue/page-1.html
max_pages: 3
min_delay: 1.0
items: article.product_pod
key: [url]
fields:
  title:    {css: "h3 a", attr: title, required: true}
  url:      {css: "h3 a", attr: href, absolute: true, required: true}
  price:    {css: p.price_color, type: float}
  rating:   {css: p.star-rating, attr: class, regex: 'star-rating (\w+)', type: int,
             map: {One: 1, Two: 2, Three: 3, Four: 4, Five: 5}}
  in_stock: {css: p.availability, type: bool, regex: 'In stock', default: false}
next: {css: "li.next a", attr: href}
```

### Option 2: Python (`adapters/my_niche.py`)

```python
from pydantic import BaseModel
from crawlkit import Adapter, RawResponse


class Item(BaseModel):
    id: str
    title: str
    price: int | None = None


class MyNiche(Adapter):
    name = "my_niche"
    schema = Item
    min_delay = 2.0
    track_removals = True  # Mark a missing key as `removed` after a run that finishes without errors

    def seeds(self):
        return ["https://example.com/api/items?page=1"]

    def parse(self, raw: RawResponse):
        return [Item(**x) for x in raw.json()["items"]]

    def key(self, record: Item) -> str:
        return record.id


ADAPTER = MyNiche
```

---

## Built-in adapters

Run `crawlkit list` to see all adapters. Discovery prioritizes `CRAWLKIT_ADAPTERS`, then the project's `adapters/` directory, then the bundled adapters:

| Adapter | Type | Source | Example use |
|---|---|---|---|
| `vcb_fx` | YAML (XML) | Vietcombank XML feed | Track exchange rates over time, with `volatile: true` for `as_of` |
| `books` | YAML (HTML) | `books.toscrape.com` | Demonstrate HTML extraction, regex/mapping, and `next` pagination |
| `weather` | Python (JSON) | Open-Meteo API | Fetch hourly weather data for three Vietnamese cities and track forecast revisions |
| `rss_news` | Python (XML) | VnExpress, Tuổi Trẻ | Fetch recent news and track changes to headlines and summaries |

---

## Key CLI commands

| Command | What it does |
|---|---|
| `crawlkit init [dir] --name <niche>` | Scaffold a project with `crawlkit.yaml` and a GitHub Actions workflow |
| `crawlkit new <name> [--py]` | Create a YAML adapter (default) or Python adapter in `adapters/` |
| `crawlkit list` | List all available adapters |
| `crawlkit try <name> [--url \| --file]` | Dry-run one page, printing sample records and a table of empty-field rates to help refine selectors |
| `crawlkit run [names...] [--all] [--no-raw]` | Run a crawl and save changes |
| `crawlkit reparse <name> [--dt YYYY-MM-DD]` | Reparse `data/raw/` into `data/reparsed/` without changing live state |
| `crawlkit status [--last N]` | Show recent run history |
| `crawlkit query "<SQL>" [--csv out.csv]` | Query the DuckDB views `<adapter>` and `<adapter>_history` |
| `crawlkit export [--out dir]` | Export all current and historical tables to Parquet |

---

## Output layout (`data/`)

| Path | Contents |
|---|---|
| `raw/<adapter>/dt=YYYY-MM-DD/<sha1>.bin.gz` | Gzip-compressed source response for use with `reparse` |
| `raw/<adapter>/manifest.jsonl` | Mapping `hash → url, fetched_at, status` |
| `records/<adapter>/dt=YYYY-MM-DD/*.jsonl` | Only `new`, `changed`, and `removed` records, with `_key` and `_scraped_at` |
| `state/<adapter>.json` | Latest state of each key (`hash`, `first_seen`, `last_seen`) |
| `runs/<adapter>.jsonl` | Per-run statistics, timing, and errors |
| `export/*.parquet` | Parquet files written by `crawlkit export` |

---

## Run on a schedule with GitHub Actions

The example workflow in [`.github/workflows/crawl.yml`](.github/workflows/crawl.yml) runs daily at 08:00 Vietnam time:
- It commits data (`records/`, `state/`, `runs/`) to the orphan **`data`** branch to preserve history across runs without adding generated files to `main`.
- Add the `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` secrets in the repository settings to receive Telegram alerts when an adapter fails.

## Responsible use
- Respect `robots.txt`, configure a minimum delay per host (`min_delay`), and declare a clear `User-Agent`.
- Prefer public APIs, RSS, or XML feeds before using a headless browser.
- Don't collect personally identifying information, such as phone numbers, email addresses, or exact street addresses. Publish only aggregated or anonymized data.

## Development and testing

```bash
ruff check .
pytest -q
```
