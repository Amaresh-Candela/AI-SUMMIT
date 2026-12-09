"""Code map: symbol locations, call graph and the six-part match key for every function.

The key for a function covers everything its behavior depends on, computed over the
transitive closure of repo functions it calls:
  fn       - its own parsed structure
  callees  - parsed structure of every repo function it calls, all the way down
  consts   - values of module constants / class attributes it (or a callee) reads
  configs  - normalized content of config files it (or a callee) references
  types    - shape of repo classes used in annotations or instantiated
  deps     - versions of external libraries it imports
  dynamic  - whole-module hash when dynamic features (eval, getattr, star import...) make
             the dependencies unknowable: fail-safe, any change counts as a change
Resolution over-approximates when unsure (a method call on an unknown object counts every
repo method with that name), so a key can report a false "changed" but not a false "same".
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import sys
from pathlib import Path

from . import pyparse, repo as repo_mod
from .pyparse import CONFIG_EXTS, h

KEY_PARTS = ("fn", "callees", "consts", "configs", "types", "deps", "dynamic")
LOCKFILES = ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "poetry.lock",
             "uv.lock", "Pipfile.lock", "setup.cfg")


def module_name_for(rel: str) -> str:
    p = rel[:-3] if rel.endswith(".py") else rel
    parts = p.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def normalize_config(text: str, rel: str) -> str:
    if rel.lower().endswith(".json"):
        try:
            return json.dumps(json.loads(text), sort_keys=True)
        except ValueError:
            pass
    lines = []
    for line in text.splitlines():
        s = line.rstrip()
        if not s.strip() or s.lstrip().startswith(("#", ";", "//")):
            continue
        lines.append(s)
    return "\n".join(lines)


def normalize_text(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines() if line.strip())


class SymbolNotFound(Exception):
    def __init__(self, text: str, candidates: list[str]):
        self.text, self.candidates = text, candidates
        super().__init__(f"symbol not found or ambiguous: {text!r}")


class CodeMap:
    def __init__(self, root: Path, cache=None):
        self.root = Path(root)
        self.cache = cache
        self.files: list[str] = []
        self.file_set: set[str] = set()
        self.modules: dict[str, dict] = {}        # dotted module name -> summary
        self.path_mod: dict[str, str] = {}        # rel path -> module name
        self.funcs: dict[str, tuple[str, str]] = {}  # sym id -> (module, qual)
        self.by_name: dict[str, list[str]] = {}   # short name -> sym ids
        self.methods_by_name: dict[str, list[str]] = {}
        self.parse_errors: dict[str, str] = {}
        self.py_list_hash = ""
        self._direct: dict[str, dict] = {}
        self._detail: dict[str, dict] = {}
        self._sha: dict[str, str | None] = {}
        self._dep_versions: dict[str, str] = {}
        self._called_by: dict[str, list[str]] | None = None

    # ---------- building ----------
    def build(self) -> "CodeMap":
        self.files = repo_mod.list_files(self.root)
        self.file_set = set(self.files)
        py = [f for f in self.files if f.endswith(".py")]
        self.py_list_hash = h("\n".join(py))
        for rel in py:
            summary = self._load_summary(rel)
            if summary is None:
                continue
            mod = summary["module"]
            self.modules[mod] = summary
            self.path_mod[rel] = mod
            for qual, fn in summary["functions"].items():
                sid = f"{rel}::{qual}"
                self.funcs[sid] = (mod, qual)
                self.by_name.setdefault(fn["name"], []).append(sid)
                if fn["cls"]:
                    self.methods_by_name.setdefault(fn["name"], []).append(sid)
        return self

    def _load_summary(self, rel: str) -> dict | None:
        path = self.root / rel
        try:
            st = path.stat()
        except OSError:
            return None
        if st.st_size > repo_mod.MAX_FILE_BYTES:
            return None
        key = (str(self.root), rel, st.st_mtime_ns, st.st_size)
        if self.cache is not None:
            cached = self.cache.file_cache_get(*key)
            if cached is not None and cached.get("version") == pyparse.SUMMARY_VERSION:
                return cached
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            summary = pyparse.analyze(source, rel, module_name_for(rel))
        except (SyntaxError, ValueError, RecursionError) as e:
            self.parse_errors[rel] = str(e)
            return None
        if self.cache is not None:
            self.cache.file_cache_put(*key, summary)
        return summary

    # ---------- lookups ----------
    def sha(self, rel: str) -> str | None:
        if rel not in self._sha:
            self._sha[rel] = repo_mod.file_sha(self.root, rel)
        return self._sha[rel]

    def fn(self, sid: str) -> dict:
        mod, qual = self.funcs[sid]
        return self.modules[mod]["functions"][qual]

    def location(self, sid: str) -> tuple[str, int, int] | None:
        if sid in self.funcs:
            f = self.fn(sid)
            return sid.split("::")[0], f["lineno"], f["end"]
        rel = sid.split("::")[0]
        if rel in self.file_set:
            try:
                n = len((self.root / rel).read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                return None
            return rel, 1, max(n, 1)
        return None

    def exists(self, sid: str) -> bool:
        return sid in self.funcs or (("::" not in sid) and sid in self.file_set)

    def resolve_symbol(self, text: str) -> str:
        """Accepts 'path.py::Class.method', 'Class.method', 'method', 'pkg.mod.func', or a file path."""
        t = text.strip().replace("\\", "/")
        if t in self.funcs:
            return t
        if "::" in t:
            rel, qual = t.split("::", 1)
            in_file = [s for s in self.funcs if s.startswith(rel) or s.split("::")[0].endswith(rel)]
            cands = [s for s in in_file if s.endswith("::" + qual)]
            if not cands:  # 'file.py::method' for 'file.py::Class.method'
                cands = [s for s in in_file if s.endswith("." + qual)]
        elif t in self.file_set:
            return t
        else:
            t = re.sub(r"\(.*\)$", "", t)
            cands = [s for s in self.funcs if s.split("::")[1] == t]
            if not cands and "." in t:
                # pkg.mod.func or mod.Class.method
                cands = [s for s, (mod, qual) in self.funcs.items()
                         if f"{mod}.{qual}" == t or f"{mod}.{qual}".endswith("." + t)]
            if not cands:
                cands = list(self.by_name.get(t.split(".")[-1], []))
            if not cands:
                cands = self._class_symbols(t)
            if not cands:
                cands = [f for f in self.files if f.endswith("/" + t) or f == t]
        if len(cands) == 1:
            return cands[0]
        # name every function and method with that name, so the agent can pick one in a single retry
        hint = set(cands) | set(self.by_name.get(t.split("::")[-1].split(".")[-1], []))
        raise SymbolNotFound(text, sorted(hint)[:12])

    def _class_symbols(self, t: str) -> list[str]:
        """'Cls' or 'mod.Cls' (e.g. lf_report.lf_report) -> the class's __init__, or its file when it has none."""
        mod_part, _, cls = t.rpartition(".")
        out = []
        for mod, s in self.modules.items():
            if cls in s["classes"] and (not mod_part or mod == mod_part or mod.endswith("." + mod_part)):
                init = f"{s['path']}::{cls}.__init__"
                out.append(init if init in self.funcs else s["path"])
        return out

    def called_by(self, sid: str) -> list[str]:
        if self._called_by is None:
            rev: dict[str, set[str]] = {}
            for s in self.funcs:
                for c in self.direct(s)["callees_precise"]:
                    rev.setdefault(c, set()).add(s)
            self._called_by = {k: sorted(v) for k, v in rev.items()}
        return self._called_by.get(sid, [])

    # ---------- resolution ----------
    def _find_module(self, name: str) -> str | None:
        if not name:
            return None
        if name in self.modules:
            return name
        hits = [m for m in self.modules if m.endswith("." + name)]
        return hits[0] if len(hits) == 1 else None

    def _module_path(self, mod: str) -> str:
        return self.modules[mod]["path"]

    def _resolve_in_module(self, mod: str, name: str, out: dict, depth: int = 0) -> str | None:
        """Resolve a global name in module `mod`. Records deps into `out`. Returns a kind tag."""
        if depth > 5:
            return None
        s = self.modules[mod]
        path = s["path"]
        if name in s["functions"] and s["functions"][name]["cls"] is None:
            out["callees"].add(f"{path}::{name}")
            return "func"
        if name in s["classes"]:
            self._use_class(mod, name, out)
            return "class"
        if name in s["imports"]:
            imp = s["imports"][name]
            target = imp["module"]
            if imp["name"] is None:  # import x.y [as z]
                found = self._find_module(target)
                return "module:" + found if found else self._ext(target, out)
            sub = self._find_module(f"{target}.{imp['name']}" if target else imp["name"])
            if sub:
                return "module:" + sub
            tm = self._find_module(target)
            if tm:
                return self._resolve_in_module(tm, imp["name"], out, depth + 1)
            if imp.get("relative"):
                return None
            return self._ext(target, out)
        if name in s["consts"]:
            c = s["consts"][name]
            out["consts"][f"{path}::{name}"] = {"h": c["h"], "v": c["v"]}
            out["strs"].update(c["strs"])
            out["files"].add(path)
            return "const"
        if s["star_import"]:
            out["dynamic"].add(mod)
        return None

    def _ext(self, module: str, out: dict) -> str:
        top = (module or "").split(".")[0]
        if top:
            out["deps"].add(top)
        return "ext"

    def _use_class(self, mod: str, cls: str, out: dict) -> None:
        s = self.modules[mod]
        c = s["classes"][cls]
        out["types"][f"{s['path']}::{cls}"] = c["shape"]
        out["files"].add(s["path"])
        init = f"{s['path']}::{cls}.__init__"
        if init in self.funcs:
            out["callees"].add(init)

    def _class_lookup(self, mod: str, cls: str, attr: str, out: dict, depth: int = 0) -> bool:
        """Resolve attr on a class or its repo base classes."""
        if depth > 8 or mod not in self.modules or cls not in self.modules[mod]["classes"]:
            return False
        s = self.modules[mod]
        c = s["classes"][cls]
        if attr in c["methods"]:
            out["callees"].add(f"{s['path']}::{cls}.{attr}")
            return True
        if attr in c["attrs"]:
            a = c["attrs"][attr]
            out["consts"][f"{s['path']}::{cls}.{attr}"] = {"h": a["h"], "v": a["v"]}
            out["strs"].update(a["strs"])
            out["files"].add(s["path"])
            return True
        for base in c["bases"]:
            bname = base.split("[")[0]
            bmod, bcls = mod, bname
            if "." in bname:
                alias, bcls = bname.rsplit(".", 1)
                imp = s["imports"].get(alias)
                bmod = self._find_module(imp["module"]) if imp and imp["name"] is None else None
            elif bname in s["imports"]:
                imp = s["imports"][bname]
                bmod, bcls = self._find_module(imp["module"]), imp["name"] or bname
            if bmod and self._class_lookup(bmod, bcls, attr, out, depth + 1):
                return True
        return False

    def _over_approx(self, attr: str, out: dict) -> None:
        # Unknown receiver (x.y.f(), obj.method()): count every repo function with that name.
        for sid in self.by_name.get(attr, []):
            out["callees"].add(sid)
            out.setdefault("approx", set()).add(sid)

    def direct(self, sid: str) -> dict:
        """Direct dependencies of one function (not transitive)."""
        if sid in self._direct:
            return self._direct[sid]
        mod, qual = self.funcs[sid]
        s = self.modules[mod]
        f = s["functions"][qual]
        out: dict = {"callees": set(), "consts": {}, "types": {}, "deps": set(), "dynamic": set(),
                     "strs": set(f["strs"]), "files": {s["path"]}}
        if f["dynamic"] or s["star_import"]:
            out["dynamic"].add(mod)
        for name in f["names"]:
            if name in ("self", "cls"):
                continue
            self._resolve_in_module(mod, name, out)
        for base, attr in f["attr_refs"]:
            if base in ("self", "cls") and f["cls"]:
                if not self._class_lookup(mod, f["cls"], attr, out):
                    self._over_approx(attr, out)
                continue
            scratch: dict = {"callees": set(), "consts": {}, "types": {}, "deps": set(),
                             "dynamic": set(), "strs": set(), "files": set()}
            kind = self._resolve_in_module(mod, base, scratch)
            for k in ("deps", "dynamic"):
                out[k] |= scratch[k]
            if kind and kind.startswith("module:"):
                self._resolve_in_module(kind[7:], attr, out)
            elif kind == "class":
                cls_mod, cls_name = self._class_origin(mod, base)
                if cls_mod and not self._class_lookup(cls_mod, cls_name, attr, out):
                    self._over_approx(attr, out)
                out["types"].update(scratch["types"])
                out["files"] |= scratch["files"]
            elif kind == "ext":
                pass
            else:
                self._over_approx(attr, out)
        for attr in f["attr_calls"]:
            self._over_approx(attr, out)
        for ann in f["annotations"]:
            self._resolve_type(mod, ann, out)
        out["callees_precise"] = out["callees"] - out.get("approx", set())
        out["callees"].discard(sid)
        out["callees_precise"].discard(sid)
        # configs referenced by string literals
        configs: dict[str, str] = {}
        for sv in out["strs"]:
            if not sv.lower().endswith(CONFIG_EXTS):
                continue
            rel = self._config_path(sv, s["path"])
            if rel:
                configs[rel] = self._config_hash(rel)
        out["configs"] = configs
        out["raises"] = list(f["raises"])
        self._direct[sid] = out
        return out

    def _class_origin(self, mod: str, name: str) -> tuple[str | None, str]:
        s = self.modules[mod]
        if name in s["classes"]:
            return mod, name
        imp = s["imports"].get(name)
        if imp and imp["name"]:
            tm = self._find_module(imp["module"])
            if tm:
                return self._class_origin(tm, imp["name"])
        return None, name

    def _resolve_type(self, mod: str, name: str, out: dict) -> None:
        cmod, cname = self._class_origin(mod, name)
        if cmod:
            c = self.modules[cmod]["classes"][cname]
            out["types"][f"{self.modules[cmod]['path']}::{cname}"] = c["shape"]
            out["files"].add(self.modules[cmod]["path"])

    def _config_path(self, literal: str, from_rel: str) -> str | None:
        lit = literal.replace("\\", "/").lstrip("./")
        cands = [lit, os.path.normpath(os.path.join(os.path.dirname(from_rel), lit)).replace("\\", "/")]
        for c in cands:
            if c in self.file_set:
                return c
        hits = [f for f in self.files if f.endswith("/" + lit)]
        return hits[0] if len(hits) == 1 else None

    def _config_hash(self, rel: str) -> str:
        try:
            text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "missing"
        return h(normalize_config(text, rel))

    def _dep_version(self, top: str) -> str:
        if top in self._dep_versions:
            return self._dep_versions[top]
        if top in sys.stdlib_module_names or top in sys.builtin_module_names:
            v = f"stdlib-{sys.version_info.major}.{sys.version_info.minor}"
        else:
            v = "unknown"
            try:
                dists = importlib.metadata.packages_distributions().get(top) or [top]
                v = importlib.metadata.version(dists[0])
            except Exception:
                pass
            lock_lines = []
            for lf in LOCKFILES:
                for f in self.files:
                    if f == lf or f.endswith("/" + lf):
                        try:
                            for line in (self.root / f).read_text(encoding="utf-8", errors="replace").splitlines():
                                if re.search(rf"\b{re.escape(top.lower())}\b", line.lower()):
                                    lock_lines.append(line.strip())
                        except OSError:
                            pass
            if lock_lines:
                v += "+lock:" + h("\n".join(lock_lines))[:8]
        self._dep_versions[top] = v
        return v

    # ---------- keys ----------
    def detail(self, sid: str) -> dict:
        """Full dependency detail used as the match key. Also works for non-Python files."""
        if sid in self._detail:
            return self._detail[sid]
        if sid not in self.funcs:
            rel = sid.split("::")[0]
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                raise SymbolNotFound(sid, [])
            norm = normalize_config(text, rel) if rel.lower().endswith(CONFIG_EXTS) else normalize_text(text)
            d = {"fn": h(norm), "callees": {}, "consts": {}, "configs": {}, "types": {}, "deps": {},
                 "dynamic": {}, "files": {rel: self.sha(rel)}, "pylist": None, "kind": "file"}
            self._detail[sid] = d
            return d
        seen = {sid}
        queue = [sid]
        callees: dict[str, str] = {}
        consts: dict = {}
        configs: dict = {}
        types: dict = {}
        deps: set[str] = set()
        dynamic: dict[str, str] = {}
        files: set[str] = set()
        while queue:
            cur = queue.pop()
            d = self.direct(cur)
            if cur != sid:
                callees[cur] = self.fn(cur)["fn_hash"]
            consts.update(d["consts"])
            configs.update(d["configs"])
            types.update(d["types"])
            deps |= d["deps"]
            for m in d["dynamic"]:
                dynamic[self.modules[m]["path"]] = self.modules[m]["module_hash"]
            files |= d["files"] | set(d["configs"])
            for c in d["callees"]:
                if c not in seen and c in self.funcs:
                    seen.add(c)
                    queue.append(c)
        detail = {
            "fn": self.fn(sid)["fn_hash"],
            "callees": dict(sorted(callees.items())),
            "consts": dict(sorted(consts.items())),
            "configs": dict(sorted(configs.items())),
            "types": dict(sorted(types.items())),
            "deps": {d: self._dep_version(d) for d in sorted(deps)},
            "dynamic": dict(sorted(dynamic.items())),
            "files": {f: self.sha(f) for f in sorted(files)},
            "pylist": self.py_list_hash,
            "kind": "function",
        }
        self._detail[sid] = detail
        return detail

    def scopes(self, sid: str) -> dict:
        """How closely each part of sid's key belongs to it, from the current code:
        core = what sid itself uses for certain (its precisely resolved calls, constants, config files,
        classes, libraries); deep = the same for functions reached through precise calls only.
        Anything else in the key came from an over-approximated call (obj.method() with an unknown obj)."""
        empty = {p: set() for p in DIFF_PARTS}
        if sid not in self.funcs:
            return {"core": empty, "deep": {p: set() for p in DIFF_PARTS}}

        def take(d: dict, into: dict, precise_calls: set) -> None:
            into["callees"] |= precise_calls
            into["consts"] |= set(d["consts"])
            into["configs"] |= set(d["configs"])
            into["types"] |= set(d["types"])
            into["deps"] |= set(d["deps"])
            into["dynamic"] |= {self.modules[m]["path"] for m in d["dynamic"]}

        d0 = self.direct(sid)
        core = {p: set() for p in DIFF_PARTS}
        take(d0, core, set(d0["callees_precise"]))
        deep = {p: set() for p in DIFF_PARTS}
        seen, queue = {sid}, [c for c in d0["callees_precise"] if c in self.funcs]
        seen |= set(queue)
        while queue:
            cur = queue.pop()
            d = self.direct(cur)
            take(d, deep, {cur} | set(d["callees_precise"]))
            for c in d["callees_precise"]:
                if c not in seen and c in self.funcs:
                    seen.add(c)
                    queue.append(c)
        for p in DIFF_PARTS:
            deep[p] -= core[p]
        deep["callees"].discard(sid)
        return {"core": core, "deep": deep}


def key_parts(detail: dict) -> dict:
    return {p: h(json.dumps(detail.get(p), sort_keys=True)) for p in KEY_PARTS}


def fast_path_unchanged(cm: CodeMap, old: dict) -> bool:
    """True when every file the key was computed from is byte-identical and no Python file was
    added or removed (which could change name resolution)."""
    if old.get("kind") == "function" and old.get("pylist") != cm.py_list_hash:
        return False
    files = old.get("files") or {}
    return bool(files) and all(cm.sha(f) == sha for f, sha in files.items())


DIFF_PARTS = ("callees", "consts", "configs", "types", "deps", "dynamic")
_LABELS = {"callees": "called function", "consts": "constant", "configs": "config file", "types": "class",
           "deps": "library", "dynamic": "dynamic module"}


def changes(old: dict, new: dict) -> list[dict]:
    """What changed between two details, one item per thing: {part, key, op (changed|new|removed), old, new}.
    part "fn" is the symbol's own code. Constants whose value reads the same are left out: their hash moved
    but nothing a reader could act on did (e.g. `logger = logging.getLogger(__name__)` in a moved module)."""
    items: list[dict] = []
    if old.get("fn") != new.get("fn"):
        items.append({"part": "fn", "key": "", "op": "changed", "old": None, "new": None,
                      "file": new.get("kind") != "function"})
    for part in DIFF_PARTS:
        o, n = old.get(part) or {}, new.get(part) or {}
        for k in sorted(set(o) | set(n)):
            if k not in n:
                items.append({"part": part, "key": k, "op": "removed", "old": o[k], "new": None})
            elif k not in o:
                items.append({"part": part, "key": k, "op": "new", "old": None, "new": n[k]})
            elif o[k] != n[k]:
                if part == "consts" and isinstance(o[k], dict) and o[k].get("v") == n[k].get("v"):
                    continue
                items.append({"part": part, "key": k, "op": "changed", "old": o[k], "new": n[k]})
    return items


def change_text(item: dict, name: str) -> str:
    """One readable line for a change item; `name` is how to call the thing (see core.display_names)."""
    part, op = item["part"], item["op"]
    if part == "fn":
        return "file content changed" if item.get("file") else "its own code changed"
    label = _LABELS[part]
    if part == "deps":
        name = item["key"]
    if op == "removed":
        return f"{label} {name} no longer used/present"
    if op == "new":
        return f"new {label} {name}"
    if part == "consts":
        return f"constant {name} changed: {item['old'].get('v')} -> {item['new'].get('v')}"
    if part == "deps":
        return f"library {name} version changed: {item['old']} -> {item['new']}"
    return f"{label} {name} changed"


def diff(old: dict, new: dict, short) -> list[str]:
    """Human-readable list of what changed between two details. `short(sid)` names a symbol."""
    return [change_text(c, short(c["key"]) if c["key"] else "") for c in changes(old, new)]
