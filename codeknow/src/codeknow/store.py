"""SQLite store: notes, targets (fingerprints), search keys (embeddings), usage events,
and the local code-map cache. One file, local-first; a team server can replace the note
tables later behind the same methods."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS repo (
  repo_id TEXT PRIMARY KEY, display_name TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS note (
  note_id TEXT PRIMARY KEY, repo_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT, summary TEXT,
  body TEXT NOT NULL, status TEXT NOT NULL, grounding TEXT NOT NULL, issues TEXT,
  reuse_count INTEGER DEFAULT 0, flag_count INTEGER DEFAULT 0, author_label TEXT, agent TEXT,
  commit_sha TEXT, branch TEXT, created_at REAL, last_verified_at REAL, superseded_by TEXT);
CREATE INDEX IF NOT EXISTS note_repo ON note(repo_id, status);
CREATE TABLE IF NOT EXISTS note_target (
  id INTEGER PRIMARY KEY, note_id TEXT NOT NULL, path TEXT, symbol TEXT NOT NULL, role TEXT,
  detail TEXT NOT NULL, key_parts TEXT NOT NULL, algorithm TEXT);
CREATE INDEX IF NOT EXISTS target_note ON note_target(note_id);
CREATE INDEX IF NOT EXISTS target_symbol ON note_target(symbol);
CREATE TABLE IF NOT EXISTS search_key (
  id INTEGER PRIMARY KEY, note_id TEXT NOT NULL, repo_id TEXT NOT NULL, source TEXT, text TEXT,
  embedding BLOB, embed_model TEXT);
CREATE INDEX IF NOT EXISTS key_repo ON search_key(repo_id);
CREATE TABLE IF NOT EXISTS usage_event (
  id INTEGER PRIMARY KEY, note_id TEXT, repo_id TEXT, event TEXT, similarity REAL,
  est_tokens_saved INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS flag (
  id INTEGER PRIMARY KEY, note_id TEXT, reason TEXT, at REAL);
CREATE TABLE IF NOT EXISTS file_cache (
  root TEXT, path TEXT, mtime_ns INTEGER, size INTEGER, summary TEXT,
  PRIMARY KEY (root, path));
"""

LIVE_STATUSES = ("active", "incomplete")


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    # ---------- file cache ----------
    def file_cache_get(self, root: str, path: str, mtime_ns: int, size: int) -> dict | None:
        r = self.db.execute("SELECT mtime_ns, size, summary FROM file_cache WHERE root=? AND path=?",
                            (root, path)).fetchone()
        if r and r["mtime_ns"] == mtime_ns and r["size"] == size:
            return json.loads(r["summary"])
        return None

    def file_cache_put(self, root: str, path: str, mtime_ns: int, size: int, summary: dict) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO file_cache VALUES (?,?,?,?,?)",
                            (root, path, mtime_ns, size, json.dumps(summary)))

    # ---------- repos / notes ----------
    def ensure_repo(self, repo_id: str, name: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO repo VALUES (?,?,?)", (repo_id, name, time.time()))

    def add_note(self, *, repo_id: str, kind: str, title: str, summary: str, body: dict, status: str,
                 grounding: str, issues: list[str], author: str | None, agent: str | None,
                 commit: str | None, branch: str | None) -> str:
        note_id = "n_" + secrets.token_hex(4)
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO note (note_id, repo_id, kind, title, summary, body, status, grounding, issues,"
                " author_label, agent, commit_sha, branch, created_at, last_verified_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (note_id, repo_id, kind, title, summary, json.dumps(body), status, grounding,
                 json.dumps(issues), author, agent, commit, branch, now, now))
        return note_id

    def add_target(self, note_id: str, path: str, symbol: str, role: str, detail: dict,
                   key_parts: dict, algorithm: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO note_target (note_id, path, symbol, role, detail, key_parts, algorithm)"
                " VALUES (?,?,?,?,?,?,?)",
                (note_id, path, symbol, role, json.dumps(detail), json.dumps(key_parts), algorithm))

    def add_search_key(self, note_id: str, repo_id: str, source: str, text: str,
                       embedding: np.ndarray | None, model: str | None) -> None:
        blob = embedding.astype(np.float32).tobytes() if embedding is not None else None
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO search_key (note_id, repo_id, source, text, embedding, embed_model)"
                " VALUES (?,?,?,?,?,?)", (note_id, repo_id, source, text, blob, model))

    def has_search_text(self, note_id: str, text: str) -> bool:
        return self.db.execute("SELECT 1 FROM search_key WHERE note_id=? AND lower(text)=lower(?)",
                               (note_id, text)).fetchone() is not None

    def note(self, note_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM note WHERE note_id=?", (note_id,)).fetchone()
        return self._note_row(r) if r else None

    def _note_row(self, r: sqlite3.Row) -> dict:
        d = dict(r)
        d["body"] = json.loads(d["body"])
        d["issues"] = json.loads(d["issues"] or "[]")
        return d

    def targets(self, note_id: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM note_target WHERE note_id=? ORDER BY id", (note_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"])
            d["key_parts"] = json.loads(d["key_parts"])
            out.append(d)
        return out

    def live_notes_for_symbols(self, repo_id: str, symbols: list[str]) -> list[str]:
        if not symbols:
            return []
        q = ",".join("?" * len(symbols))
        rows = self.db.execute(
            f"SELECT DISTINCT n.note_id FROM note n JOIN note_target t ON t.note_id=n.note_id"
            f" WHERE n.repo_id=? AND n.status IN ('active','incomplete') AND t.symbol IN ({q})",
            (repo_id, *symbols)).fetchall()
        return [r["note_id"] for r in rows]

    def supersede(self, old_ids: list[str], new_id: str) -> None:
        if not old_ids:
            return
        with self.lock, self.db:
            for oid in old_ids:
                self.db.execute("UPDATE note SET status='superseded', superseded_by=? WHERE note_id=?",
                                (new_id, oid))

    def copy_questions(self, from_ids: list[str], to_id: str) -> list[tuple[str, bytes | None, str | None]]:
        if not from_ids:
            return []
        q = ",".join("?" * len(from_ids))
        return [(r["text"], r["embedding"], r["embed_model"]) for r in self.db.execute(
            f"SELECT text, embedding, embed_model FROM search_key WHERE note_id IN ({q})"
            f" AND source='question'", from_ids).fetchall()]

    def add_search_key_raw(self, note_id: str, repo_id: str, source: str, text: str,
                           blob: bytes | None, model: str | None) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO search_key (note_id, repo_id, source, text, embedding, embed_model)"
                " VALUES (?,?,?,?,?,?)", (note_id, repo_id, source, text, blob, model))

    def set_status(self, note_id: str, status: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE note SET status=? WHERE note_id=?", (status, note_id))

    def mark_served(self, note_id: str, verified: bool) -> None:
        with self.lock, self.db:
            if verified:
                self.db.execute(
                    "UPDATE note SET reuse_count=reuse_count+1, last_verified_at=?,"
                    " grounding=CASE WHEN grounding='claimed' AND reuse_count+1>=2 AND flag_count=0"
                    " THEN 'confirmed' ELSE grounding END WHERE note_id=?", (time.time(), note_id))

    def flag(self, note_id: str, reason: str) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("UPDATE note SET status='flagged', flag_count=flag_count+1 WHERE note_id=?",
                                  (note_id,))
            if cur.rowcount:
                self.db.execute("INSERT INTO flag (note_id, reason, at) VALUES (?,?,?)",
                                (note_id, reason, time.time()))
            return cur.rowcount > 0

    def log(self, note_id: str | None, repo_id: str, event: str, similarity: float | None = None,
            tokens: int | None = None) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT INTO usage_event (note_id, repo_id, event, similarity, est_tokens_saved, at)"
                            " VALUES (?,?,?,?,?,?)", (note_id, repo_id, event, similarity, tokens, time.time()))

    # ---------- search ----------
    def search_keys(self, repo_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT k.id, k.note_id, k.source, k.text, k.embedding, k.embed_model FROM search_key k"
            " JOIN note n ON n.note_id=k.note_id WHERE k.repo_id=? AND n.status IN ('active','incomplete')",
            (repo_id,)).fetchall()
        return [dict(r) for r in rows]

    def live_notes(self, repo_id: str, kind: str | None = None) -> list[dict]:
        sql = "SELECT * FROM note WHERE repo_id=? AND status IN ('active','incomplete')"
        args: list = [repo_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        return [self._note_row(r) for r in self.db.execute(sql, args).fetchall()]

    def stats(self, repo_id: str | None = None) -> dict:
        where, args = ("WHERE repo_id=?", [repo_id]) if repo_id else ("", [])
        notes = self.db.execute(f"SELECT kind, status, COUNT(*) c FROM note {where} GROUP BY kind, status",
                                args).fetchall()
        events = self.db.execute(
            f"SELECT event, COUNT(*) c, COALESCE(SUM(est_tokens_saved),0) t FROM usage_event {where} GROUP BY event",
            args).fetchall()
        return {"notes": [dict(r) for r in notes], "events": [dict(r) for r in events]}
