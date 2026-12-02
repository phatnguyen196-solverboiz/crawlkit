"""Declarative adapters: describe a niche in YAML, no Python needed.

Example (HTML):
    name: books
    format: html                 # html | json | xml
    seeds: ["https://books.toscrape.com/catalogue/page-{page}.html"]
    pages: [1, 3]                # expands {page} in seeds
    items: article.product_pod   # CSS selector (html/xml) or dotted path (json)
    key: [url]                   # field(s) identifying a record across runs
    fields:
      title: {css: "h3 a", attr: title, required: true}
      url:   {css: "h3 a", attr: href, absolute: true}
      price: {css: p.price_color, type: float}
    page_fields:                 # evaluated once per page, merged into every item
      category: {css: "div.page-header h1"}
    next: {css: "li.next a", attr: href}

Field options
    css / path      where to read (CSS inside the item, or dotted JSON path `a.b.0.c`)
    attr            attribute name (default: text content)   [html/xml]
    all             return a list of all matches
    regex           keep group 1 (or whole match)
    map             value lookup table, e.g. {One: 1, Two: 2}
    type            str | int | float | bool | vnd   (vnd: "1.250.000 Ä‘" -> 1250000)
    absolute        resolve relative URL against the page URL
    from: url       use the page URL itself
    volatile        stored, but ignored when deciding if a record changed
    default / required
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import yaml
from pydantic import BaseModel, create_model

from .adapter import Adapter, RawResponse

TYPES: dict[str, type] = {"str": str, "int": int, "float": float, "bool": bool, "vnd": int}


# ---------- value conversion ----------
def _to_number(s: str, kind: str):
    s = str(s).strip()
    if kind == "vnd":
        digits = re.sub(r"[^\d]", "", s)
        return int(digits) if digits else None
    m = re.search(r"-?[\d,]*\.?\d+", s.replace(" ", ""))
    if not m:
        return None
    num = float(m.group().replace(",", ""))
    return int(num) if kind == "int" else num


def convert(value: Any, spec: dict) -> Any:
    if value is None:
        return spec.get("default")
    if isinstance(value, list):
        return [convert(v, {**spec, "all": False}) for v in value]
    if isinstance(value, str):
        value = re.sub(r"\s+", " ", value).strip()
        if rx := spec.get("regex"):
            m = re.search(rx, value)
            if not m:
                return spec.get("default")
            value = m.group(1) if m.groups() else m.group(0)
    if "map" in spec:
        value = spec["map"].get(value, spec.get("default"))
    kind = spec.get("type", "str")
    if value is None or value == "":
        return spec.get("default")
    if kind in ("int", "float", "vnd") and not isinstance(value, (int, float)):
        return _to_number(value, kind)
    if kind == "bool" and isinstance(value, str):
        if spec.get("regex"):  # regex matched -> True
            return True
        return value.lower() in ("1", "true", "yes", "y", "cÃ³", "cÃ²n hÃ ng", "in stock")
    if kind == "str":
        return str(value)
    return value


# ---------- extraction ----------
def _json_path(obj: Any, path: str) -> Any:
    if not path:
        return obj
    for part in path.split("."):
        if obj is None:
            return None
        if isinstance(obj, list):
            if part == "*":
                continue
            obj = obj[int(part)] if part.lstrip("-").isdigit() and int(part) < len(obj) else None
        else:
            obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def _node_value(node, attr: str | None) -> Any:
    if attr is None:
        return node.text(separator=" ")
    attrs = {k.lower(): v for k, v in (node.attributes or {}).items()}
    return attrs.get(attr.lower())


def _extract_html(root, spec: dict, page_url: str) -> Any:
    if spec.get("from") == "url":
        return page_url
    css = spec.get("css")
    nodes = root.css(css) if css else [root]
    vals = [_node_value(n, spec.get("attr")) for n in nodes]
    if spec.get("absolute"):
        vals = [urljoin(page_url, v) if v else v for v in vals]
    if spec.get("all"):
        return [v for v in vals if v is not None]
    return vals[0] if vals else None


def _extract_json(obj, spec: dict, page_url: str) -> Any:
    if spec.get("from") == "url":
        return page_url
    v = _json_path(obj, spec.get("path", ""))
    if spec.get("absolute") and isinstance(v, str):
        v = urljoin(page_url, v)
    return v


# ---------- adapter ----------
class DeclarativeAdapter(Adapter):
    def __init__(self, spec: dict):
        self.spec = spec
        self.format = spec.get("format", "html")
        if self.format not in ("html", "json", "xml"):
            raise ValueError(f"unknown format {self.format!r}")
        self.fields: dict[str, dict] = {k: (v if isinstance(v, dict) else {"css": v})
                                        for k, v in spec["fields"].items()}
        self.page_fields: dict[str, dict] = spec.get("page_fields", {})
        key = spec.get("key") or list(self.fields)[:1]
        self.key_fields = [key] if isinstance(key, str) else list(key)
        # class-level knobs read by the runner
        self.name = spec["name"]
        self.description = spec.get("description", "")
        self.min_delay = float(spec.get("min_delay", 1.0))
        self.respect_robots = bool(spec.get("respect_robots", True))
        self.headers = spec.get("headers", {})
        self.render = bool(spec.get("render", False))
        self.max_pages = int(spec.get("max_pages", 50))
        self.track_removals = bool(spec.get("track_removals", False))
        self.volatile_fields = tuple(k for k, v in {**self.page_fields, **self.fields}.items()
                                     if v.get("volatile"))
        self.schema = self._build_schema()

    def _build_schema(self) -> type[BaseModel]:
        defs: dict[str, Any] = {}
        for name, f in {**self.page_fields, **self.fields}.items():
            t: Any = TYPES[f.get("type", "str")]
            if f.get("all"):
                t = list[t]
            defs[name] = (t, ...) if f.get("required") else (t | None, None)
        model_name = re.sub(r"\W", "", self.spec["name"].title()) + "Record"
        return create_model(model_name, **defs)

    def seeds(self) -> list[str]:
        seeds = self.spec["seeds"]
        if "pages" in self.spec:
            a, b = self.spec["pages"]
            return [s.format(page=p) if "{page}" in s else s
                    for s in seeds for p in range(int(a), int(b) + 1)]
        return list(seeds)

    def _root(self, raw: RawResponse):
        if self.format == "json":
            return raw.json()
        return raw.html()

    def _fields(self, node, fields, page_url):
        ex = _extract_json if self.format == "json" else _extract_html
        return {k: convert(ex(node, s, page_url), s) for k, s in fields.items()}

    def parse(self, raw: RawResponse) -> list[dict]:
        root = self._root(raw)
        page = self._fields(root, self.page_fields, raw.url)
        items_sel = self.spec.get("items", "")
        if self.format == "json":
            items = _json_path(root, items_sel) or []
            items = items if isinstance(items, list) else [items]
        else:
            items = root.css(items_sel) if items_sel else [root]
        return [{**page, **self._fields(it, self.fields, raw.url)} for it in items]

    def next_links(self, raw: RawResponse) -> list[str]:
        nxt = self.spec.get("next")
        if not nxt:
            return []
        root = self._root(raw)
        ex = _extract_json if self.format == "json" else _extract_html
        v = ex(root, {**nxt, "absolute": True, "all": True}, raw.url)
        v = v if isinstance(v, list) else [v]
        return [u for u in v if u]

    def key(self, record: BaseModel) -> str:
        return "|".join(str(getattr(record, k)) for k in self.key_fields)


def load_spec(path: str | Path) -> DeclarativeAdapter:
    spec = yaml.safe_load(Path(path).read_text("utf-8"))
    spec.setdefault("name", Path(path).stem)
    return DeclarativeAdapter(spec)
