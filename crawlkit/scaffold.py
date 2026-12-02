"""Files written by `crawlkit init` and `crawlkit new`."""

REPO = "https://github.com/phatnguyen196-solverboiz/crawlkit"

CONFIG = """\
# crawlkit project config
data_dir: data            # raw / records / state / runs
adapters_dir: adapters    # your adapters: *.yaml (no code) or *.py
run: [{first}]            # what `crawlkit run` runs when given no names
"""

GITIGNORE = """\
data/
__pycache__/
.venv/
"""

YAML_ADAPTER = """\
# {name}: TODO which question does this data answer, and for whom?
# Tune it with:   crawlkit try {name}        (fetches 1 page, shows parsed records)
name: {name}
description: TODO
format: html              # html | json | xml
seeds:
  - https://books.toscrape.com/catalogue/page-{{page}}.html
pages: [1, 2]             # expands {{page}}; or use `next:` below to follow links
min_delay: 2.0            # be polite: seconds between requests to one host
track_removals: false     # true if every run sees the FULL listing
items: article.product_pod   # CSS selector (html/xml) or dotted path (json)
key: [url]                # field(s) that identify a record across runs
fields:
  title: {{css: "h3 a", attr: title, required: true}}
  url:   {{css: "h3 a", attr: href, absolute: true, required: true}}
  price: {{css: p.price_color, type: float}}      # types: str int float bool vnd
# page_fields:            # read once per page, copied into every record
#   category: {{css: h1}}
# next: {{css: "li.next a", attr: href}}
"""

PY_ADAPTER = '''\
"""{name}: TODO which question does this data answer, and for whom?"""
from pydantic import BaseModel

from crawlkit import Adapter, RawResponse


class Item(BaseModel):
    id: str
    title: str
    price: float | None = None


class {cls}(Adapter):
    name = "{name}"
    description = "TODO"
    schema = Item
    min_delay = 2.0
    # track_removals = True       # if each run sees the full listing
    # volatile_fields = ("views",) # stored, but not counted as a change

    def seeds(self):
        return ["https://dummyjson.com/products?limit=30"]

    def parse(self, raw: RawResponse):
        return [Item(id=str(p["id"]), title=p["title"], price=p.get("price"))
                for p in raw.json()["products"]]

    def next_links(self, raw: RawResponse):
        return []

    def key(self, record: Item) -> str:
        return record.id


ADAPTER = {cls}
'''

WORKFLOW = """\
# Scheduled crawl. Data is committed to the orphan `data` branch so history persists between
# runs and the main branch stays code-only. Optional secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
name: crawl
on:
  schedule:
    - cron: "0 1 * * *"   # 08:00 Vietnam time, daily
  workflow_dispatch:
permissions:
  contents: write
concurrency: crawl
jobs:
  crawl:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {{ fetch-depth: 0 }}
      - uses: actions/setup-python@v5
        with: {{ python-version: "3.12" }}
      - run: {install}
      - name: Attach data branch at ./data
        run: |
          git config user.name  "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          if git ls-remote --exit-code --heads origin data >/dev/null; then
            git worktree add data origin/data && git -C data switch -c data
          else
            git worktree add --orphan -b data data
          fi
      - name: Crawl
        env:
          TELEGRAM_BOT_TOKEN: ${{{{ secrets.TELEGRAM_BOT_TOKEN }}}}
          TELEGRAM_CHAT_ID: ${{{{ secrets.TELEGRAM_CHAT_ID }}}}
        run: crawlkit run --no-raw
        continue-on-error: true
      - name: Commit data
        run: |
          cd data
          git add -A
          git diff --cached --quiet || git commit -m "data: $(date -u +%Y-%m-%dT%H:%MZ)"
          git push origin data
"""

README = """\
# {project}

Data collected with [crawlkit]({repo}).

```bash
crawlkit list              # adapters available here
crawlkit try {first}       # dry run: fetch 1 page, show parsed records + empty fields
crawlkit run               # run adapters listed in crawlkit.yaml
crawlkit status            # last runs
crawlkit query "select * from {first} limit 5"
```
"""
