"""Engine: recall (search + verify + render), remember (validate + fingerprint + save), flag.

Runs on each developer's machine because it needs the code. Storage, embeddings and search live
in a backend: LocalBackend (this machine) or RemoteBackend (the team server).
Used by the MCP server and the CLI (and later by agent hooks).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import cards, config, observed, repo as repo_mod
from .backend import BackendUnavailable, LocalBackend, default_backend, terms
from .codemap import CodeMap, SymbolNotFound, change_text, changes, fast_path_unchanged, key_parts
from .pyparse import ALGORITHM
from .redact import redact_value
from .store import Store

NOTHING = "No saved knowledge."
GREETING = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|ok|okay|yes|no|good (morning|night))\W*$", re.I)
MAX_PRIMARY = 5
MAX_TOTAL = 8
STALE_CORE_CHANGES = 8     # own code changed and this many direct dependencies too: the card is mostly wrong
FEW_SAME_NAME = 2          # a guessed call with at most this many same-named functions counts as known
MAX_CHANGED_LINES = 6      # CHANGED lines per note; the rest are counted, `codeknow show` lists them all


def short(sid: str) -> str:
    return sid.split("::", 1)[1] if "::" in sid else sid


def display_names(keys: list[str]) -> dict[str, str]:
    """short(key) for each key, with the module added where two keys would read the same
    (robo.logger and utils.logger instead of logger twice)."""
    count: dict[str, int] = {}
    for k in set(keys):
        count[short(k)] = count.get(short(k), 0) + 1
    out = {}
    for k in keys:
        s = short(k)
        if count[s] > 1 and "::" in k:
            s = f"{Path(k.split('::')[0]).stem}.{s}"
        out[k] = s
    return out


@dataclass
class Ctx:
    root: Path
    repo_id: str
    name: str
    cm: CodeMap


class Engine:
    def __init__(self, backend=None, cache: Store | None = None):
        self.backend = backend or default_backend()
        # code-map parse cache: always local (never uploaded)
        self.cache = cache or (self.backend.store if isinstance(self.backend, LocalBackend) else Store(config.db_path()))

    # ---------- context ----------
    def context(self, repo_path: str | Path | None) -> Ctx:
        root = repo_mod.find_root(repo_path or Path.cwd())
        repo_id, name = repo_mod.repo_identity(root)
        self.backend.ensure_repo(repo_id, name)
        return Ctx(root, repo_id, name, CodeMap(root, self.cache).build())

    # ---------- verify ----------
    def verify(self, ctx: Ctx, note: dict, question: str | None = None) -> dict:
        """Check a note against the current code.

        state: verified | partial | stale | outdated | incomplete
        changes:    {symbol: [line]}  changes worth showing: its own code, and what the note talks about or the
                    question asks about, among what the symbol uses for certain (core) or reaches through
                    precise calls (deep)
        hidden:     {symbol: n}       other changes among what it uses directly that neither mentions
        background: {symbol: line}    one summary of changes in deeper code and in over-approximated calls
                                      (obj.stop() with an unknown obj counts every stop() in the repo);
                                      these never decide the state
        all:        {symbol: [line]}  every change, for `codeknow show`
        A function whose own code changed along with many of its direct dependencies is "stale": the card
        is mostly wrong, so it is not shown, only named. Facts depend on their subject's own code only.
        """
        out = {"state": "verified", "changes": {}, "hidden": {}, "background": {}, "all": {}, "missing": []}
        note_text = cards.as_text(note.get("body")) + "\n" + (note.get("title") or "")
        # question words that only name the note's own subject ("youtube test" for lf_interop_youtube.py)
        # say nothing about which part of it the question is about
        subject = terms(" ".join([note.get("title") or ""] + [t["symbol"].replace("/", " ") for t in note["targets"]]))
        q_terms = terms(question or "") - subject
        decisive = False
        stale = False
        for t in note["targets"]:
            sym, old = t["symbol"], t["detail"]
            if not ctx.cm.exists(sym):
                out["missing"].append(sym)
                continue
            if fast_path_unchanged(ctx.cm, old):
                continue
            if note["kind"] == "fact" and sym in ctx.cm.funcs:
                # a fact depends on its subject's own code only; skip the (possibly huge) full key
                if old.get("fn") != ctx.cm.fn(sym)["fn_hash"]:
                    out["changes"][sym] = out["all"][sym] = ["its own code changed"]
                    decisive = True
                continue
            try:
                new = ctx.cm.detail(sym)
            except SymbolNotFound:
                out["missing"].append(sym)
                continue
            if key_parts(new) == t["key_parts"]:
                continue
            items = changes(old, new)
            if not items:
                continue
            names = display_names([c["key"] for c in items if c["key"]])
            out["all"][sym] = [change_text(c, names.get(c["key"], "")) for c in items]
            sc = ctx.cm.scopes(sym)
            shown, hidden, back = [], 0, []
            own = False
            core_n = 0
            for c in items:
                line = change_text(c, names.get(c["key"], "")) + self._where(ctx, c, sym)
                if c["part"] == "fn":
                    own = True
                    shown.insert(0, line)
                    continue
                if note["kind"] == "fact":
                    continue  # a fact is about what its subject is, not about everything that code calls
                level = self._level(ctx, c, sc)
                talked = self._talked_about(c, note_text, q_terms)
                if level == "core":
                    core_n += 1
                    if talked:
                        shown.append(line)
                    else:
                        hidden += 1
                elif level == "deep" and talked:
                    shown.append(line)
                else:
                    back.append(c)
            if shown or hidden:
                decisive = True
                if shown:
                    out["changes"][sym] = shown
                if hidden:
                    out["hidden"][sym] = hidden
            if back:
                out["background"][sym] = self._background_line(ctx, back)
            if own and core_n >= STALE_CORE_CHANGES and note["kind"] in ("function", "howto"):
                stale = True
        if out["missing"]:
            out["state"] = "outdated"
        elif stale:
            out["state"] = "stale"
        elif decisive:
            out["state"] = "partial"
        if note["status"] == "incomplete" and out["state"] == "verified":
            out["state"] = "incomplete"
        return out

    def _level(self, ctx: Ctx, c: dict, sc: dict) -> str:
        """core | deep | guess for one change item (a thing no longer used counts by where it was named)."""
        part, key = c["part"], c["key"]
        if key in sc["core"][part]:
            return "core"
        if key in sc["deep"][part]:
            return "deep"
        if part == "callees":
            # a call the resolver could only guess, but there are few functions of that name: as good as known
            name = short(key).split(".")[-1]
            if 0 < len(ctx.cm.by_name.get(name, [])) <= FEW_SAME_NAME and c["op"] != "removed":
                return "deep"
        return "guess"

    @staticmethod
    def _talked_about(c: dict, note_text: str, q_terms: set[str]) -> bool:
        """Does the note name this thing, or does the question ask about it?"""
        if not c["key"]:
            return True
        name = short(c["key"]).split(".")[-1] if c["part"] != "configs" else c["key"].split("/")[-1]
        if cards.mentions(note_text, name):
            return True
        return bool(q_terms) and bool(terms(name) & q_terms)

    @staticmethod
    def _where(ctx: Ctx, c: dict, sym: str) -> str:
        """' (path Lx-y)' for a changed function, so the agent re-reads only those lines."""
        target = sym if c["part"] == "fn" else c["key"] if c["part"] == "callees" and c["op"] != "removed" else None
        loc = ctx.cm.location(target) if target else None
        return f" ({loc[0]} L{loc[1]}-{loc[2]})" if loc else ""

    @staticmethod
    def _background_line(ctx: Ctx, items: list[dict]) -> str:
        files: dict[str, int] = {}
        for c in items:
            f = c["key"].split("::")[0] if "::" in c["key"] else (c["key"] if c["part"] in ("configs", "dynamic")
                                                                    else "libraries")
            files[f] = files.get(f, 0) + 1
        top = sorted(files.items(), key=lambda kv: (-kv[1], kv[0]))
        named = ", ".join(f"{f} ({n})" for f, n in top[:3])
        more = f" and {len(top) - 3} more file(s)" if len(top) > 3 else ""
        return f"{len(items)} in deeper or possible calls ({named}{more})"

    # ---------- recall ----------
    def recall(self, question: str, repo_path=None, files: list[str] | None = None,
               symbols: list[str] | None = None, error_text: str | None = None,
               compact: bool = False) -> str:
        q = (question or "").strip()
        probe = " ".join(x for x in [q, error_text or ""] if x).strip()
        if len(probe) < 3 or (GREETING.match(q) and not error_text) or len(probe) > 8000:
            return NOTHING
        try:
            ctx = self.context(repo_path)
            return self._recall(ctx, q, probe, files, symbols, error_text, compact)
        except BackendUnavailable as e:
            return f"{NOTHING} ({e})"
        except Exception as e:  # fail safe: never break the agent
            return f"{NOTHING} (codeknow error: {type(e).__name__}: {e})"

    def _recall(self, ctx: Ctx, q, probe, files, symbols, error_text, compact: bool = False) -> str:
        want_syms: set[str] = set()
        for s in symbols or []:
            try:
                want_syms.add(ctx.cm.resolve_symbol(s))
            except SymbolNotFound as e:
                want_syms.update(e.candidates)
        res = self.backend.search(ctx.repo_id, probe, error_text, sorted(want_syms), list(files or []))
        hits = res["hits"]
        if not hits:
            self.backend.missed(ctx.repo_id)
            return NOTHING
        notes = {h["note"]["note_id"]: h["note"] for h in hits[:MAX_PRIMARY]}
        sims = {h["note"]["note_id"]: h["cos"] for h in hits}
        chosen = list(notes)

        # expand: related errors / bugs / facts / cards on the same symbols
        subj_syms = sorted({t["symbol"] for n in notes.values() for t in n["targets"]})
        for n in self.backend.related(ctx.repo_id, subj_syms):
            if n and n["note_id"] not in notes and len(chosen) < MAX_TOTAL:
                notes[n["note_id"]] = n
                chosen.append(n["note_id"])
        # facts are only served alongside a function card (short facts alone cost more than they save)
        if not any(notes[n]["kind"] == "function" for n in chosen):
            chosen = [n for n in chosen if notes[n]["kind"] != "fact"]

        results = []
        for nid in chosen:
            v = self.verify(ctx, notes[nid], q)
            if v["state"] == "outdated":
                self.backend.set_status(nid, "outdated")
                continue
            results.append((nid, v))
        if not results:
            self.backend.missed(ctx.repo_id)
            return NOTHING

        text, served = self._render(ctx, notes, results, compact)
        for nid, v in served:
            tokens = self._est_saved(ctx, notes[nid]["targets"]) if v["state"] == "verified" else None
            self.backend.served(ctx.repo_id, nid, v["state"], sims.get(nid), tokens, q or None)
        return text

    def _est_saved(self, ctx: Ctx, targets: list[dict]) -> int:
        """Tokens of code a verified note stands in for: the function itself and the repo functions it
        calls directly (precisely resolved), each counted once, at ~4 characters per token. The old estimate
        walked every transitive callee, including over-approximated ones, and reported millions per lookup."""
        syms: set[str] = set()
        for t in targets:
            s = t["symbol"]
            syms.add(s)
            if s in ctx.cm.funcs:
                syms |= set(ctx.cm.direct(s)["callees_precise"])
        chars = 0
        files: dict[str, list[str]] = {}
        for s in syms:
            loc = ctx.cm.location(s)
            if not loc:
                continue
            if loc[0] not in files:
                try:
                    files[loc[0]] = (ctx.root / loc[0]).read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    files[loc[0]] = []
            chars += sum(len(x) + 1 for x in files[loc[0]][loc[1] - 1:loc[2]])
        return chars // 4

    def _render(self, ctx: Ctx, notes: dict, results: list, compact: bool = False) -> tuple[str, list]:
        budget = config.budget_chars()
        groups = {"verified": [], "partial": [], "incomplete": []}
        # how-to notes first: one replaces several function cards and the library reads behind them, so it
        # must not be the note that the size budget pushes out
        for nid, v in sorted(results, key=lambda r: notes[r[0]]["kind"] != "howto"):
            groups["partial" if v["state"] == "stale" else v["state"]].append((nid, v))
        sections = [
            ("verified", "VERIFIED: code unchanged since this was learned. Answer from it; do not re-read this code."),
            ("partial", "PARTIAL: mostly still valid. Re-read only what is listed under 'changed'."),
            ("incomplete", "UNVERIFIED (card incomplete): use as a pointer only; read the code it names."),
        ]
        out = ["[codeknow] Saved knowledge for this repo, checked against your current code."]
        served = []
        omitted = 0
        used = len(out[0])
        for state, title in sections:
            first = True
            for nid, v in groups[state]:
                block = self._render_note(ctx, notes[nid], v, compact)
                if used + len(block) + len(title) > budget and served:
                    omitted += 1
                    continue
                room = max(budget - used - len(title), 800)
                if len(block) > room:  # the first note alone is too long: never hand the agent more than the budget
                    block = block[:room].rsplit("\n", 1)[0] + (
                        f"\n    (note cut for length; full note: codeknow show {nid})")
                if first:
                    out.append("\n" + title)
                    used += len(title) + 1
                    first = False
                out.append(block)
                used += len(block)
                served.append((nid, v))
        if omitted:
            out.append(f"\n({omitted} more related note(s) omitted for length; call recall with a narrower question.)")
        if compact:
            out.append("\n(Cards shortened. For a full card call recall with symbols=[\"<function>\"].)")
        rules = ("\nRules: read code only for changed parts, 'not covered' parts, or questions beyond these notes. "
                 "Always read code before editing it. If a note is wrong, call flag(note_id, reason).")
        if any(v["state"] == "verified" for _, v in served):
            rules += (" If the question assumes something these notes contradict (see 'does NOT'), trust the "
                      "notes and say so. Do not call remember for functions that have a VERIFIED card here.")
        out.append(rules)
        return "\n".join(out), served

    def _render_note(self, ctx: Ctx, note: dict, v: dict, compact: bool = False, full: bool = False) -> str:
        kind, body = note["kind"], dict(note["body"])
        locs = []
        for t in note["targets"]:
            loc = ctx.cm.location(t["symbol"])
            if loc:
                locs.append(f"{loc[0]} L{loc[1]}-{loc[2]}")
        trust = f"reused {note['reuse_count']}x, {note['grounding']}"
        if note.get("author_label"):
            trust += f", by {note['author_label']}"
        label = "how-to (follow these steps; no need to re-read the example or the calls it lists)" \
            if kind == "howto" and v["state"] == "verified" else kind
        if kind == "bug":
            st = cards.as_text(body.get("state")).lower()
            if st == "open" and v["state"] == "partial":
                label = "bug (open; code changed since: possibly fixed, re-check)"
            elif st == "fixed":
                label = "bug (fixed; history: why the code is the way it is)"
            else:
                label = f"bug ({st})"
        head = f"- [{note['note_id']}] {label}: {note['title']} | {', '.join(locs)} | {trust}"
        if v["state"] == "stale" and not full:
            n = sum(len(x) for x in v.get("all", {}).values())
            return (head + f"\n    OUT OF DATE: its own code and {n - 1} things it depends on changed since this "
                    "was saved, so the card is mostly wrong. Read the current code and save a fresh card.")
        lines = [head]
        cap = None if full else MAX_CHANGED_LINES
        for sym in note_syms(note):
            ch = v.get("all", {}).get(sym, []) if full else v["changes"].get(sym, [])
            for c in ch[:cap]:
                lines.append(f"    CHANGED ({short(sym)}): {c}")
            if full:
                continue
            # everything not listed, in one line: the agent knows the rest changed without reading it all
            more = max(len(ch) - MAX_CHANGED_LINES, 0) + v.get("hidden", {}).get(sym, 0)
            parts = [f"{more} more in code it uses directly"] if more else []
            if v.get("background", {}).get(sym):
                parts.append(v["background"][sym])
            if parts:
                lines.append(f"    ALSO CHANGED ({short(sym)}), not described by this note: {'; '.join(parts)}. "
                             f"Re-read only if the question is about them (codeknow show {note['note_id']} lists all).")
        if note["status"] == "incomplete" and note["issues"]:
            lines.append("    card gaps: " + "; ".join(note["issues"][:4]))
        if kind == "function" and note["targets"] and ctx.cm.exists(note["targets"][0]["symbol"]) \
                and note["targets"][0]["symbol"] in ctx.cm.funcs:
            # from the current code map, so cards saved before a resolver fix still name every callee
            callees = ctx.cm.direct(note["targets"][0]["symbol"])["callees_precise"]
            body["calls"] = ", ".join(sorted(short(c) for c in callees)) or "none in this repo"
        lines.append(cards.render_body(kind, body, compact=compact))
        if kind == "function":
            nc = cards.as_text(body.get("not_covered")).strip() or "nothing listed"
            lines.append(f"    Not covered: {nc}")
        return "\n".join(lines)

    def _verified_card(self, ctx: Ctx, sym: str) -> dict | None:
        """The active function card for sym that still matches the code, if any."""
        for n in self.backend.related(ctx.repo_id, [sym]):
            if n and n["kind"] == "function" and n["status"] == "active" \
                    and n["targets"] and n["targets"][0]["symbol"] == sym \
                    and self.verify(ctx, n)["state"] == "verified":
                return n
        return None

    # ---------- remember ----------
    def remember(self, notes: list[dict], repo_path=None, question: str | None = None,
                 agent: str | None = None, grounding: str = "claimed") -> str:
        if isinstance(notes, dict):
            notes = [notes]
        if not notes:
            return "Nothing to save: pass at least one note."
        try:
            ctx = self.context(repo_path)
        except BackendUnavailable as e:
            return f"NOT SAVED: {e}"
        commit, branch = repo_mod.head(ctx.root)
        author = repo_mod.author(ctx.root)
        report = []
        for i, raw in enumerate(notes):
            try:
                report.append(self._remember_one(ctx, raw, question, agent, grounding, author, commit, branch))
            except _Reject as e:
                report.append(f"note {i + 1}: NOT SAVED: {e}")
            except BackendUnavailable as e:
                report.append(f"note {i + 1}: NOT SAVED: {e}")
        return "\n".join(report)

    def _remember_one(self, ctx: Ctx, raw: dict, question, agent, grounding, author, commit, branch) -> str:
        if not isinstance(raw, dict):
            raise _Reject("each note must be an object with 'kind', 'symbols' and the kind's fields")
        kind = str(raw.get("kind", "")).strip().lower()
        sym_in = raw.get("symbols", raw.get("symbol"))
        if isinstance(sym_in, str):
            sym_in = [sym_in]
        sym_in = [s for s in (sym_in or []) if isinstance(s, str) and s.strip()]
        fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {
            k: v for k, v in raw.items() if k not in ("kind", "symbol", "symbols", "question", "fields")}
        q = (raw.get("question") or question or "").strip()

        errs = cards.check_fields(kind, fields)
        if errs:
            raise _Reject("; ".join(errs) + f". Required for {kind}: "
                          f"{', '.join(cards.KINDS.get(kind, {}).get('required', []))}")
        if not sym_in:
            raise _Reject(f"'symbols' is required ({cards.KINDS[kind]['symbols']})")
        syms = []
        dropped: list[str] = []
        for i, s in enumerate(sym_in):
            try:
                syms.append(ctx.cm.resolve_symbol(s))
            except SymbolNotFound as e:
                if kind == "howto" and i > 0:
                    # a library call named loosely must not cost the whole how-to; the example (first) must resolve
                    dropped.append(s)
                    continue
                hint = f" Did you mean: {', '.join(e.candidates)}" if e.candidates else ""
                raise _Reject(f"symbol {s!r} not found in this repo or ambiguous.{hint}")
        syms = list(dict.fromkeys(syms))
        if kind == "function" and len(syms) != 1:
            raise _Reject("a function card describes exactly one symbol; save one card per function")

        if kind == "function":
            kept = self._verified_card(ctx, syms[0])
            if kept:
                # Re-saving a card that still matches the code only churns it (and resets its reuse history).
                # Count it as a confirmation instead. A wrong card must be flagged first.
                self.backend.served(ctx.repo_id, kept["note_id"], "reconfirmed")
                return (f"Kept {kept['note_id']} ({short(syms[0])}): a verified card already matches this code, "
                        "so nothing new was saved. If that card is wrong, call flag on it, then remember again.")

        func_syms = [s for s in syms if s in ctx.cm.funcs]
        if grounding == "claimed" and func_syms and all(observed.was_read(ctx.repo_id, s) for s in func_syms):
            grounding = "observed"  # the Stop hook saw the agent read this code in full

        fields, redactions = redact_value(fields)
        q = redact_value(q)[0] if q else q
        issues: list[str] = []
        body = dict(fields)
        if kind == "function" and syms[0] in ctx.cm.funcs:
            sid = syms[0]
            d = ctx.cm.direct(sid)
            body["signature"] = ctx.cm.fn(sid)["signature"]
            body["calls"] = ", ".join(sorted(short(c) for c in d["callees_precise"])) or "none in this repo"
            body["called_by"] = ", ".join(short(c) for c in ctx.cm.called_by(sid)) or "nothing in this repo"
            deps = [f"{short(k)} = {v['v']}" for k, v in sorted(d["consts"].items())]
            deps += [f"config file {c}" for c in sorted(d["configs"])]
            body["depends_on"] = deps or "none"
            issues = cards.check_function_against_code(fields, d, short)
        title = cards.title_for(kind, fields, short(syms[0]))
        summary = cards.summary_for(kind, fields)

        roles = {"function": "subject", "fact": "subject", "bug": "subject", "howto": "subject"}
        targets = []
        for i, s in enumerate(syms):
            detail = ctx.cm.detail(s)
            targets.append({"path": s.split("::")[0], "symbol": s,
                            "role": roles.get(kind) or ("raises" if i == 0 else "handles"),
                            "detail": detail, "key_parts": key_parts(detail), "algorithm": ALGORITHM})
        texts = [list(t) for t in cards.search_texts(kind, title, summary, fields)]
        if q:
            texts.append(["question", q])
        note = {"kind": kind, "title": title, "summary": summary, "body": body,
                "status": "incomplete" if issues else "active", "grounding": grounding, "issues": issues,
                "author": author, "agent": agent, "commit": commit, "branch": branch}
        res = self.backend.save_note(ctx.repo_id, note, targets, texts)

        msg = f"Saved {res['note_id']} ({kind}: {title})"
        if res["replaced"]:
            msg += f", replacing {', '.join(res['replaced'])}"
        if dropped:
            msg += f"; not linked (not found in this repo): {', '.join(dropped)}"
        if redactions:
            msg += f"; {redactions} secret(s)/long code block(s) removed"
        if not res["embedded"]:
            msg += "; embedding service unavailable, keyword search only for now"
        if issues:
            msg += (". Saved as INCOMPLETE (won't be served as verified): " + "; ".join(issues)
                    + ". Call remember again for this symbol with these gaps filled.")
        return msg

    # ---------- flag / inspect ----------
    def flag(self, note_id: str, reason: str) -> str:
        if not reason or not reason.strip():
            return "Give a reason: what does the note get wrong?"
        try:
            ok = self.backend.flag(note_id.strip(), reason.strip())
        except BackendUnavailable as e:
            return f"Not flagged: {e}"
        return f"Flagged {note_id}; it will no longer be served." if ok else f"No note {note_id!r}."

    def show(self, note_id: str, repo_path=None) -> str:
        n = self.backend.get_note(note_id)
        if not n:
            return f"No note {note_id!r}."
        ctx = self.context(repo_path)
        v = self.verify(ctx, n) if n["repo_id"] == ctx.repo_id else {"state": "other repo", "changes": {}, "all": {}}
        return f"status={n['status']} check={v['state']}\n" + self._render_note(ctx, n, v, full=True)

    def stats_text(self, repo_path=None) -> str:
        try:
            ctx = self.context(repo_path)
            s = self.backend.stats(ctx.repo_id)
            head = f"repo {ctx.name}"
        except BackendUnavailable as e:
            return f"codeknow stats unavailable: {e}"
        except Exception:
            s = self.backend.stats(None)
            head = "all repos"
        lines = [f"codeknow stats ({head}; {self.backend.describe()})", "notes:"]
        lines += [f"  {r['kind']:<9} {r['status']:<11} {r['c']}" for r in s["notes"]] or ["  none"]
        lines.append("lookups:")
        lines += [f"  {r['event']:<18} {r['c']:>5}" + (f"   code tokens not re-read ~{r['t']}" if r["t"] else "")
                  for r in s["events"]] or ["  none"]
        return "\n".join(lines)


def note_syms(note: dict) -> list[str]:
    return [t["symbol"] for t in note["targets"]]


class _Reject(Exception):
    pass
