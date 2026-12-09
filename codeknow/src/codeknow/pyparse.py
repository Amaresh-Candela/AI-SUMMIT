"""Per-file Python analysis. Produces a JSON-serializable summary that the code map caches.

Hashes are taken over the parsed structure (ast.dump without positions), with docstrings
removed, so blank lines, comments, formatting and docstring edits do not change them.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import warnings

CONFIG_EXTS = (".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties")
DYNAMIC_NAMES = {"eval", "exec", "globals", "locals", "vars", "getattr", "setattr", "delattr",
                 "__import__", "import_module"}
ALGORITHM = "py-ast-v1"
SUMMARY_VERSION = 2  # bump when analyze() output changes: cached summaries of older versions are re-parsed


def _import_module_target(value: ast.AST | None) -> str | None:
    """'pkg.mod' for `importlib.import_module("pkg.mod")` / `import_module("pkg.mod")`, else None."""
    if not isinstance(value, ast.Call) or not value.args:
        return None
    f = value.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
    arg = value.args[0]
    if name == "import_module" and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    return None


def h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _strip_doc(body: list) -> list:
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body or [ast.Pass()]


def node_hash(node: ast.AST) -> str:
    n = copy.deepcopy(node)
    for sub in ast.walk(n):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            sub.body = _strip_doc(sub.body)
    return h(ast.dump(n, include_attributes=False))


def _short(src: str, n: int = 60) -> str:
    src = " ".join(src.split())
    return src if len(src) <= n else src[: n - 1] + "…"


def _strs(node: ast.AST) -> list[str]:
    return sorted({c.value for c in ast.walk(node)
                   if isinstance(c, ast.Constant) and isinstance(c.value, str) and 0 < len(c.value) < 300})


def _value_info(value: ast.AST | None) -> dict:
    if value is None:
        return {"h": h("<annotation-only>"), "v": "<no value>", "strs": []}
    return {"h": h(ast.dump(value, include_attributes=False)), "v": _short(ast.unparse(value)),
            "strs": [s for s in _strs(value) if s.lower().endswith(CONFIG_EXTS)]}


def _target_names(t: ast.AST) -> list[str]:
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, (ast.Tuple, ast.List)):
        return [n for e in t.elts for n in _target_names(e)]
    return []


def _top_level_stmts(body: list) -> list:
    """Top-level statements, looking one level into if/try blocks (guarded imports and constants)."""
    out = []
    for s in body:
        out.append(s)
        if isinstance(s, ast.If):
            out.extend(s.body + s.orelse)
        elif isinstance(s, ast.Try):
            out.extend(s.body + s.orelse + s.finalbody + [x for hd in s.handlers for x in hd.body])
    return out


def _resolve_relative(module_name: str, is_pkg: bool, level: int, mod: str | None) -> str:
    if level == 0:
        return mod or ""
    parts = module_name.split(".")
    base = parts if is_pkg else parts[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join([p for p in base + ([mod] if mod else []) if p])


def signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    sig = f"{prefix}{node.name}({ast.unparse(node.args)})"
    if node.returns is not None:
        sig += f" -> {ast.unparse(node.returns)}"
    return sig


def _function_info(node: ast.FunctionDef | ast.AsyncFunctionDef, qual: str, cls: str | None) -> dict:
    locals_: set[str] = set()
    a = node.args
    for arg in a.posonlyargs + a.args + a.kwonlyargs + ([a.vararg] if a.vararg else []) + ([a.kwarg] if a.kwarg else []):
        locals_.add(arg.arg)
    global_decl: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Global, ast.Nonlocal)):
            global_decl.update(sub.names)
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
            locals_.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and sub is not node:
            locals_.add(sub.name)
        elif isinstance(sub, ast.arg):
            locals_.add(sub.arg)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            for al in sub.names:
                locals_.add((al.asname or al.name).split(".")[0])
    locals_ -= global_decl

    names: set[str] = set()
    attr_refs: set[tuple[str, str]] = set()
    attr_calls: set[str] = set()
    raises: set[str] = set()
    dynamic = False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            if sub.id in DYNAMIC_NAMES:
                dynamic = True
            if sub.id not in locals_ or sub.id in ("self", "cls"):
                names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            if sub.attr in DYNAMIC_NAMES:
                dynamic = True
            if isinstance(sub.value, ast.Name):
                base = sub.value.id
                if base in locals_ and base not in ("self", "cls"):
                    attr_calls.add(sub.attr)  # local object: method unknown -> over-approximate
                else:
                    attr_refs.add((base, sub.attr))
            else:
                attr_calls.add(sub.attr)
        elif isinstance(sub, ast.Raise) and sub.exc is not None:
            exc = sub.exc.func if isinstance(sub.exc, ast.Call) else sub.exc
            if isinstance(exc, ast.Name):
                raises.add(exc.id)
            elif isinstance(exc, ast.Attribute):
                raises.add(exc.attr)

    annotations: set[str] = set()
    ann_nodes = [x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs if x.annotation is not None]
    if node.returns is not None:
        ann_nodes.append(node.returns)
    for an in ann_nodes:
        for sub in ast.walk(an):
            if isinstance(sub, ast.Name):
                annotations.add(sub.id)
            elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                annotations.add(sub.value.split("[")[0].split(".")[-1])

    start = min([d.lineno for d in node.decorator_list] + [node.lineno])
    return {
        "qual": qual, "name": node.name, "cls": cls,
        "lineno": start, "end": node.end_lineno or node.lineno,
        "fn_hash": node_hash(node), "signature": signature(node),
        "names": sorted(names), "attr_refs": sorted(map(list, attr_refs)),
        "attr_calls": sorted(attr_calls), "raises": sorted(raises),
        "annotations": sorted(annotations), "strs": _strs(node), "dynamic": dynamic,
    }


def analyze(source: str, rel_path: str, module_name: str) -> dict:
    """Summarize one Python module. Raises SyntaxError if it does not parse."""
    with warnings.catch_warnings():  # repo code with bad escapes must not spam the agent's hook output
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(source)
    is_pkg = rel_path.endswith("__init__.py")
    summary: dict = {"path": rel_path, "module": module_name, "star_import": False,
                     "module_hash": node_hash(tree), "imports": {}, "consts": {}, "classes": {},
                     "functions": {}, "version": SUMMARY_VERSION}
    for s in _top_level_stmts(tree.body):
        # Module-level aliases made at runtime (common when folder names are not valid identifiers):
        #   realm = importlib.import_module("py-json.realm")   ->  import of module py-json.realm
        #   Realm = realm.Realm                                 ->  from py-json.realm import Realm
        if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name):
            alias = s.targets[0].id
            target = _import_module_target(s.value)
            if target:
                summary["imports"][alias] = {"module": target, "name": None}
                continue
            v = s.value
            if isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name):
                imp = summary["imports"].get(v.value.id)
                if imp and imp["name"] is None:
                    summary["imports"][alias] = {"module": imp["module"], "name": v.attr}
                    continue
        if isinstance(s, ast.Import):
            for al in s.names:
                if al.asname:
                    summary["imports"][al.asname] = {"module": al.name, "name": None}
                else:
                    top = al.name.split(".")[0]
                    summary["imports"][top] = {"module": top, "name": None}
        elif isinstance(s, ast.ImportFrom):
            mod = _resolve_relative(module_name, is_pkg, s.level, s.module)
            for al in s.names:
                if al.name == "*":
                    summary["star_import"] = True
                    continue
                summary["imports"][al.asname or al.name] = {"module": mod, "name": al.name,
                                                            "relative": s.level > 0}
        elif isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = s.targets if isinstance(s, ast.Assign) else [s.target]
            for t in targets:
                for n in _target_names(t):
                    summary["consts"][n] = _value_info(s.value)
        elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            summary["functions"][s.name] = _function_info(s, s.name, None)
        elif isinstance(s, ast.ClassDef):
            shape = copy.deepcopy(s)
            for i, item in enumerate(shape.body):
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    item.body = [ast.Pass()]
            attrs: dict = {}
            methods: list[str] = []
            for item in s.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{s.name}.{item.name}"
                    summary["functions"][qual] = _function_info(item, qual, s.name)
                    methods.append(item.name)
                elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    for t in targets:
                        for n in _target_names(t):
                            attrs[n] = _value_info(item.value)
            summary["classes"][s.name] = {
                "bases": [ast.unparse(b) for b in s.bases], "shape": node_hash(shape),
                "attrs": attrs, "methods": methods,
                "lineno": min([d.lineno for d in s.decorator_list] + [s.lineno]),
                "end": s.end_lineno or s.lineno,
            }
    return summary
