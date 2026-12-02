"""crawlkit: adapter-based, polite crawling core with change history.

    from crawlkit import Adapter, RawResponse, run, load_adapter
"""
from .core.adapter import Adapter, RawResponse
from .core.runner import RunResult, list_adapters, load_adapter, reparse, run

__version__ = "0.3.0"
__all__ = ["Adapter", "RawResponse", "RunResult", "list_adapters", "load_adapter", "reparse",
           "run", "__version__"]
