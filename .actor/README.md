# Website Change Tracker - price & content monitor

Stop re-downloading whole pages to find out what moved. This Actor crawls a page (or a list of
pages), remembers what it saw, and returns **only what changed since the last run**:

| `_status` | Meaning |
|---|---|
| `new` | A record appeared for the first time |
| `changed` | A known record changed. `_changes` lists exactly which fields: `{"price": {"old": 120, "new": 99}}` |
| `removed` | A record that was there before is gone (only reported after a complete, clean crawl) |

No code needed: describe the page with a short YAML spec, or start from a built-in source.

## What you can monitor
- Competitor **prices, stock, ratings** on product listing pages
- **Job boards, real-estate or classified listings** (new / removed / repriced)
- **News and RSS**: edited titles or summaries
- **FX rates, weather, public data feeds** (JSON, XML, HTML)

## How it works
1. Pick a **Monitor ID**. Runs with the same ID share history (stored in a named Key-Value Store in *your* account).
2. The first run records the baseline and reports everything as `new`.
3. Every later run reports only differences. Schedule it hourly or daily.

## Input
| Field | Description |
|---|---|
| **Built-in source** | `books` (demo), `vcb_fx`, `rss_news`, `weather` |
| **Custom YAML spec** | Your own page, see below. Takes priority over the built-in source |
| **Start URLs** | Override the spec's seed URLs |
| **Monitor ID** | Name of the history. Use one per watch list |
| **Output** | `changes` (default) or `snapshot` (also lists every record currently known) |
| **Max pages**, **Delay**, **Parallel requests** | Crawl size and politeness (the delay is enforced per host) |
| **Respect robots.txt** | On by default |
| **Proxy** | Optional Apify Proxy or your own proxies |

### Custom YAML spec
```yaml
name: shop
format: html            # html | json | xml
seeds:
  - https://example.com/products?page=1
items: div.product       # one record per match
key: [sku]               # what identifies a record between runs
fields:
  sku:   {css: ".sku", required: true}
  title: {css: "h3 a", attr: title}
  url:   {css: "h3 a", attr: href, absolute: true}
  price: {css: ".price", type: vnd}     # str | int | float | bool | vnd
  stock: {css: ".stock", type: bool, regex: "In stock", default: false}
next: {css: "li.next a", attr: href}     # pagination
```
Other options: `track_removals: true` (report `removed` records, use it only when every run sees the full list), `regex`, `map`, `volatile` (ignore a field such as "updated 3 min ago" when comparing),
`pages: [1, 5]`. Python adapters cannot be uploaded, for security.

## Output example
```json
{
  "_status": "changed",
  "_key": "A1",
  "_changes": { "price": { "old": 120, "new": 99 } },
  "_scraped_at": "2026-12-04T10:00:00+00:00",
  "sku": "A1", "title": "Ao thun", "price": 99
}
```
Open the **Changes** view in the Dataset tab for a table, or export to JSON / CSV / Excel, or
connect a webhook / Zapier / Make to be notified of every change.

## Good to know
- **Polite by default**: honours `robots.txt` (including `Crawl-delay`), rate-limits per host,
  retries with backoff and `Retry-After`, and uses conditional requests where servers support them.
- **Safe**: requests to private / internal addresses are blocked; response size is capped.
- **Resilient**: progress is checkpointed, so a platform migration continues instead of restarting.
- **Honest runs**: a run with many failed pages or a sudden drop in records is flagged in the
  status message instead of silently reporting success.
- **Spending limit**: changes that do not fit in your limit are held back and delivered first on the next run.
- Pages that need JavaScript rendering are not supported by this Actor. Prefer the site's JSON API or RSS feed.
- You are responsible for complying with the target site's terms and applicable law. Do not collect personal data.

## Pricing
Pay per result: you are charged per `new` / `changed` / `removed` record delivered, not per page crawled.
(Event name for pricing configuration: `result`.)
