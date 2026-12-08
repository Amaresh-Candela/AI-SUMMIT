"""Local record of functions an agent was seen reading in full (written by the Stop hook).

When `remember` saves a card for a function recorded here, the card gets grounding 'observed'
(proven read) instead of 'claimed'. Machine-local; entries expire.
"""

from __future__ import annotations

import json
import time

from . import config

TTL = 12 * 3600


def _path():
    return config.data_dir() / "observed.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(repo_id: str, symbols: list[str]) -> None:
    if not symbols:
        return
    data = _load()
    now = time.time()
    for rid in list(data):
        data[rid] = {s: t for s, t in data[rid].items() if now - t < TTL}
        if not data[rid]:
            del data[rid]
    repo = data.setdefault(repo_id, {})
    for s in symbols:
        repo[s] = now
    _path().write_text(json.dumps(data), encoding="utf-8")


def was_read(repo_id: str, symbol: str) -> bool:
    t = _load().get(repo_id, {}).get(symbol)
    return t is not None and time.time() - t < TTL
