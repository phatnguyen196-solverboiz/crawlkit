"""Project config + adapter discovery.

A crawlkit *project* is any folder with (optionally) a `crawlkit.yaml`:

    data_dir: data              # where raw/records/state/runs go
    adapters_dir: adapters      # your own adapters (*.yaml, *.py, or packages)
    run: [weather, my_niche]    # default set for `crawlkit run` without arguments

Adapters are looked up in: CRAWLKIT_ADAPTERS (os.pathsep separated) -> project adapters_dir
-> adapters bundled with crawlkit. A project adapter overrides a bundled one with the same name.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "adapters"
CONFIG_NAME = "crawlkit.yaml"


@dataclass
class Config:
    root: Path = field(default_factory=Path.cwd)
    data_dir: str = "data"
    adapters_dir: str = "adapters"
    run: list[str] = field(default_factory=list)

    @property
    def data_path(self) -> Path:
        return (self.root / self.data_dir).resolve()

    @property
    def adapters_path(self) -> Path:
        return (self.root / self.adapters_dir).resolve()

    def search_dirs(self) -> list[Path]:
        env = [Path(p) for p in os.getenv("CRAWLKIT_ADAPTERS", "").split(os.pathsep) if p]
        dirs = [*env, self.adapters_path]
        return [d for d in dirs if d.is_dir()]


def load_config(start: Path | None = None) -> Config:
    """Find crawlkit.yaml in `start` or its parents; defaults if none."""
    start = (start or Path.cwd()).resolve()
    for d in (start, *start.parents):
        f = d / CONFIG_NAME
        if f.exists():
            raw = yaml.safe_load(f.read_text("utf-8")) or {}
            return Config(root=d, data_dir=raw.get("data_dir", "data"),
                          adapters_dir=raw.get("adapters_dir", "adapters"),
                          run=list(raw.get("run", [])))
    return Config(root=start)


# ---------------- discovery ----------------
def _entries(d: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for p in d.iterdir():
        if p.name.startswith(("_", ".")):
            continue
        if p.suffix in (".yaml", ".yml"):
            out[p.stem] = p
        elif p.suffix == ".py":
            out[p.stem] = p
        elif p.is_dir() and (p / "__init__.py").exists():
            out[p.name] = p / "__init__.py"
    return out


def _plugins() -> dict:
    """Adapters shipped by other pip packages, registered under the `crawlkit.adapters`
    entry-point group, e.g. in the plugin's pyproject.toml:

        [project.entry-points."crawlkit.adapters"]
        shopee_price = "crawlkit_shopee:ShopeeAdapter"
    """
    from importlib.metadata import entry_points

    return {ep.name: ep for ep in entry_points(group="crawlkit.adapters")}


def discover(cfg: Config | None = None) -> dict[str, Path | str]:
    """name -> path (YAML/py file) or 'builtin:<module>' for bundled Python packages."""
    cfg = cfg or load_config()
    found: dict[str, Path | str] = {}
    if BUILTIN_DIR.is_dir():
        for name, p in _entries(BUILTIN_DIR).items():
            found[name] = f"builtin:{name}" if p.name == "__init__.py" else p
    for name in _plugins():  # installed plugins override bundled ones
        found[name] = f"plugin:{name}"
    for d in reversed(cfg.search_dirs()):  # project dirs win over everything
        found.update(_entries(d))
    return dict(sorted(found.items()))


def _load_py_file(name: str, path: Path):
    mod_name = f"crawlkit_user_adapters.{name}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _from_plugin(obj):
    """An entry point may name an Adapter class, an Adapter instance, or a module with ADAPTER."""
    from .adapter import Adapter

    obj = getattr(obj, "ADAPTER", obj)
    if isinstance(obj, type) and issubclass(obj, Adapter):
        return obj()
    if isinstance(obj, Adapter):
        return obj
    raise TypeError(f"entry point {obj!r} is not an Adapter class/instance")


def load(name: str, cfg: Config | None = None):
    from .declarative import load_spec

    p = Path(name)
    if p.suffix in (".yaml", ".yml") and p.exists():
        return load_spec(p)
    if p.suffix == ".py" and p.exists():
        return _load_py_file(p.stem, p).ADAPTER()
    where = discover(cfg).get(name)
    if where is None:
        raise KeyError(f"unknown adapter {name!r}. Try `crawlkit list`.")
    if isinstance(where, str) and where.startswith("plugin:"):
        return _from_plugin(_plugins()[where.split(":", 1)[1]].load())
    if isinstance(where, str):
        return importlib.import_module(f"crawlkit.adapters.{where.split(':', 1)[1]}").ADAPTER()
    if where.suffix in (".yaml", ".yml"):
        return load_spec(where)
    return _load_py_file(name, where).ADAPTER()
