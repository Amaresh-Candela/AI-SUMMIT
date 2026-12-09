"""Knowledge backends.

The client (MCP server on each dev machine) owns everything that needs the code: the code map,
keys, card validation, verification and rendering. A backend owns storage, embeddings and search.

  LocalBackend  - SQLite + Ollama embeddings on this machine (solo use, and inside the team server)
  RemoteBackend - HTTP client for the team server (see teamserver.py), same methods
"""

from __future__ import annotations

import re
from typing import Any

import httpx
import numpy as np

from . import cards, config
from .embed import Embedder
from .store import Store

LEARN_QUESTION_SIM = 0.45  # only learn new phrasings from clear matches

STOPWORDS = set("""a an and are as at be been but by can could did do does doing done for from had has have how
i if in into is it its me my no not of on or our please should so some such than that the their them then there
these this those to too us was we were what when where which while who why will with would you your about after
again all also any because before being both each few more most other over same very just explain tell show
work works working happen happens use used using code function file""".split())


def terms(text: str) -> set[str]:
    """Meaningful lowercase words; identifiers split on _ and camelCase; plural 's' dropped."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).replace("_", " ")):
        w = w.lower()
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if len(w) >= 2 and w not in STOPWORDS:
            out.add(w)
    return out


def _short(sid: str) -> str:
    return sid.split("::", 1)[1] if "::" in sid else sid


class BackendUnavailable(Exception):
    pass


class LocalBackend:
    def __init__(self, store: Store | None = None, embedder: Embedder | None = None):
        self.store = store or Store(config.db_path())
        self.embedder = embedder if embedder is not None else Embedder()

    def describe(self) -> str:
        return f"local database {self.store.path}"

    def _with_targets(self, note: dict | None) -> dict | None:
        if note is not None:
            note["targets"] = self.store.targets(note["note_id"])
        return note

    # ---------- reads ----------
    def ensure_repo(self, repo_id: str, name: str) -> None:
        self.store.ensure_repo(repo_id, name)

    def get_note(self, note_id: str) -> dict | None:
        return self._with_targets(self.store.note(note_id))

    def related(self, repo_id: str, symbols: list[str]) -> list[dict]:
        return [self.get_note(n) for n in self.store.live_notes_for_symbols(repo_id, list(symbols))]

    def search(self, repo_id: str, probe: str, error_text: str | None = None,
               want_syms: list[str] | None = None, want_files: list[str] | None = None,
               threshold: float | None = None) -> dict:
        """Score live notes of a repo against the question. Returns accepted hits, best first."""
        keys = self.store.search_keys(repo_id)
        if not keys:
            return {"hits": [], "embedded": False}
        threshold = config.min_similarity() if threshold is None else threshold
        cos_by_key: dict[int, float] = {}
        qv = self.embedder.embed([probe], "query") if self.embedder else None
        if qv:
            qvec = qv[0]
            for k in keys:
                if k["embedding"] and k["embed_model"] == self.embedder.model:
                    v = np.frombuffer(k["embedding"], dtype=np.float32)
                    if v.shape == qvec.shape:
                        cos_by_key[k["id"]] = float(v @ qvec)
        qterms = terms(probe)
        kw = {k["id"]: len(qterms & terms(k["text"])) / len(qterms) for k in keys} if qterms else {}
        words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", probe))
        want_syms_set = set(want_syms or [])
        want_files_set = {f.replace("\\", "/").lstrip("./") for f in want_files or [] if f}
        low_probe = probe.lower()

        by_note: dict[str, list[dict]] = {}
        for k in keys:
            by_note.setdefault(k["note_id"], []).append(k)
        hits = []
        for nid, nkeys in by_note.items():
            note = self.get_note(nid)
            cos = max((cos_by_key.get(k["id"], 0.0) for k in nkeys), default=0.0)
            kws = max((kw.get(k["id"], 0.0) for k in nkeys), default=0.0)
            sym_hit = False
            for t in note["targets"]:
                sname = _short(t["symbol"]).split(".")[-1]
                if t["symbol"] in want_syms_set or (len(sname) >= 3 and sname in words):
                    sym_hit = True
                if t["path"] and any(t["path"].endswith(f) for f in want_files_set):
                    sym_hit = True
            err_hit = False
            if note["kind"] == "error":
                msg = cards.as_text(note["body"].get("message")).lower().strip()
                et = (error_text or "").lower().strip()
                if len(msg) >= 8 and (msg in low_probe or (len(et) >= 12 and et in msg)):
                    err_hit = True
            accept = (cos >= threshold or sym_hit or err_hit
                      or (qv and cos >= threshold - 0.08 and kws >= 0.5)   # near miss, strong word overlap
                      or (not qv and kws >= 0.6))                          # embeddings down: keywords only
            if accept:
                score = cos + 0.1 * kws + (0.3 if sym_hit else 0) + (1.0 if err_hit else 0)
                hits.append({"note": note, "score": score, "cos": cos})
        hits.sort(key=lambda x: x["score"], reverse=True)
        return {"hits": hits, "embedded": bool(qv)}

    def stats(self, repo_id: str | None = None) -> dict:
        return self.store.stats(repo_id)

    # ---------- writes ----------
    def save_note(self, repo_id: str, note: dict, targets: list[dict], texts: list[list[str]]) -> dict:
        kind, title = note["kind"], note["title"]
        first = targets[0]["symbol"] if targets else None
        old = []
        for nid in self.store.live_notes_for_symbols(repo_id, [first] if first else []):
            n = self.store.note(nid)
            if not n or n["kind"] != kind:
                continue
            n_first = (self.store.targets(nid) or [{}])[0].get("symbol")
            if (kind == "function" and n_first == first) or \
                    (kind != "function" and n["title"].strip().lower() == title.strip().lower()):
                old.append(nid)
        note_id = self.store.add_note(
            repo_id=repo_id, kind=kind, title=title, summary=note.get("summary", ""), body=note["body"],
            status=note.get("status", "active"), grounding=note.get("grounding", "claimed"),
            issues=note.get("issues", []), author=note.get("author"), agent=note.get("agent"),
            commit=note.get("commit"), branch=note.get("branch"))
        for t in targets:
            self.store.add_target(note_id, t["path"], t["symbol"], t["role"], t["detail"], t["key_parts"],
                                  t.get("algorithm", ""))
        embedded = self._add_keys(note_id, repo_id, [(s, t) for s, t in texts])
        for text, blob, model in self.store.copy_questions(old, note_id):
            if not self.store.has_search_text(note_id, text):
                self.store.add_search_key_raw(note_id, repo_id, "question", text, blob, model)
        self.store.supersede(old, note_id)
        return {"note_id": note_id, "replaced": old, "embedded": embedded}

    def _add_keys(self, note_id: str, repo_id: str, texts: list[tuple[str, str]]) -> bool:
        texts = [(s, t) for s, t in texts if t and t.strip()]
        vecs = self.embedder.embed([t for _, t in texts], "doc") if self.embedder and texts else None
        for i, (source, text) in enumerate(texts):
            vec = vecs[i] if vecs else None
            self.store.add_search_key(note_id, repo_id, source, text, vec, self.embedder.model if vecs else None)
        return bool(vecs)

    def set_status(self, note_id: str, status: str) -> None:
        if status in ("outdated",):
            self.store.set_status(note_id, status)

    def served(self, repo_id: str, note_id: str, state: str, similarity: float | None = None,
               tokens: int | None = None, question: str | None = None) -> None:
        verified = state == "verified"
        self.store.log(note_id, repo_id, f"served_{state}", similarity, tokens)
        # "reconfirmed": an agent re-read the code and described it the same way; counts as a reuse
        self.store.mark_served(note_id, verified or state == "reconfirmed")
        if verified and question and (similarity or 0) >= LEARN_QUESTION_SIM \
                and not self.store.has_search_text(note_id, question):
            self._add_keys(note_id, repo_id, [("question", question)])

    def missed(self, repo_id: str) -> None:
        self.store.log(None, repo_id, "missed")

    def flag(self, note_id: str, reason: str) -> bool:
        return self.store.flag(note_id, reason)


class RemoteBackend:
    """Talks to a codeknow team server. url = the full link the server printed (…/k/<secret>)."""

    def __init__(self, url: str, client: httpx.Client | None = None, timeout: float = 8.0):
        self.url = url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)

    def describe(self) -> str:
        return f"team server {self.url.split('/k/')[0]}"

    def _call(self, method: str, **kwargs: Any) -> Any:
        try:
            r = self.client.post(f"{self.url}/rpc/{method}", json=kwargs)
        except httpx.HTTPError as e:
            raise BackendUnavailable(f"team server unreachable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise BackendUnavailable(f"team server error {r.status_code}: {r.text[:200]}")
        return r.json().get("result")

    def ensure_repo(self, repo_id, name):
        return self._call("ensure_repo", repo_id=repo_id, name=name)

    def get_note(self, note_id):
        return self._call("get_note", note_id=note_id)

    def related(self, repo_id, symbols):
        return self._call("related", repo_id=repo_id, symbols=list(symbols))

    def search(self, repo_id, probe, error_text=None, want_syms=None, want_files=None, threshold=None):
        return self._call("search", repo_id=repo_id, probe=probe, error_text=error_text,
                          want_syms=list(want_syms or []), want_files=list(want_files or []))

    def stats(self, repo_id=None):
        return self._call("stats", repo_id=repo_id)

    def save_note(self, repo_id, note, targets, texts):
        return self._call("save_note", repo_id=repo_id, note=note, targets=targets, texts=[list(t) for t in texts])

    def set_status(self, note_id, status):
        return self._call("set_status", note_id=note_id, status=status)

    def served(self, repo_id, note_id, state, similarity=None, tokens=None, question=None):
        return self._call("served", repo_id=repo_id, note_id=note_id, state=state, similarity=similarity,
                          tokens=tokens, question=question)

    def missed(self, repo_id):
        return self._call("missed", repo_id=repo_id)

    def flag(self, note_id, reason):
        return self._call("flag", note_id=note_id, reason=reason)


def default_backend():
    url = config.server_url()
    return RemoteBackend(url) if url else LocalBackend()
