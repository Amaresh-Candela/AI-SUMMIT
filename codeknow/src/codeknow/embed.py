"""Embeddings via an Ollama server. Failures return None so callers fall back to keyword search."""

from __future__ import annotations

import httpx
import numpy as np

from . import config

# nomic-embed models expect task prefixes; harmless for other models.
QUERY_PREFIX = "search_query: "
DOC_PREFIX = "search_document: "


class Embedder:
    def __init__(self, url: str | None = None, model: str | None = None, timeout: float = 15.0):
        self.url = (url or config.ollama_url()).rstrip("/")
        self.model = model or config.embed_model()
        self.timeout = timeout
        self.last_error: str | None = None

    def _prefixes(self) -> tuple[str, str]:
        return (QUERY_PREFIX, DOC_PREFIX) if "nomic" in self.model.lower() else ("", "")

    def embed(self, texts: list[str], kind: str = "doc") -> list[np.ndarray] | None:
        if not texts:
            return []
        q, d = self._prefixes()
        prefix = q if kind == "query" else d
        try:
            r = httpx.post(f"{self.url}/api/embed", timeout=self.timeout,
                           json={"model": self.model, "input": [prefix + t[:2000] for t in texts]})
            r.raise_for_status()
            vecs = r.json()["embeddings"]
        except Exception as e:  # network, model missing, bad JSON: fail safe
            self.last_error = f"{type(e).__name__}: {e}"
            return None
        out = []
        for v in vecs:
            a = np.asarray(v, dtype=np.float32)
            n = float(np.linalg.norm(a))
            out.append(a / n if n else a)
        return out
