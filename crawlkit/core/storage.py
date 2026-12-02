"""Raw-first storage + change detection.

data/raw/<adapter>/dt=YYYY-MM-DD/<sha1>.bin      original bytes (re-parse any time)
data/records/<adapter>/dt=YYYY-MM-DD/*.jsonl     only NEW or CHANGED records (history)
data/state/<adapter>.json                        key -> content hash (last seen)
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel


def content_hash(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha1(data).hexdigest()


class Storage:
    def __init__(self, root: str | Path, adapter: str):
        self.root = Path(root)
        self.adapter = adapter
        self.now = datetime.now(timezone.utc)
        self.dt = self.now.strftime("%Y-%m-%d")
        self.state_path = self.root / "state" / f"{adapter}.json"
        self.state: dict[str, str] = (
            json.loads(self.state_path.read_text("utf-8")) if self.state_path.exists() else {}
        )
        self._out: Path | None = None

    def save_raw(self, content: bytes) -> str:
        h = content_hash(content)
        d = self.root / "raw" / self.adapter / f"dt={self.dt}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{h}.bin").write_bytes(content)
        return h

    def _records_file(self) -> Path:
        if self._out is None:
            d = self.root / "records" / self.adapter / f"dt={self.dt}"
            d.mkdir(parents=True, exist_ok=True)
            self._out = d / f"part-{self.now.strftime('%H%M%S')}.jsonl"
        return self._out

    def write_if_changed(self, key: str, record: BaseModel, raw_hash: str) -> str:
        """Returns 'new' | 'changed' | 'unchanged'. Only new/changed are written."""
        body = record.model_dump(mode="json")
        h = content_hash(json.dumps(body, sort_keys=True, ensure_ascii=False))
        prev = self.state.get(key)
        if prev == h:
            return "unchanged"
        status = "new" if prev is None else "changed"
        self.state[key] = h
        row = {"_key": key, "_status": status, "_scraped_at": self.now.isoformat(),
               "_content_hash": h, "_raw_hash": raw_hash, **body}
        with self._records_file().open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return status

    def commit(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False), "utf-8")
