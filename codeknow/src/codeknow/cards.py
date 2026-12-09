"""Note kinds, required fields, validation against code, and rendering."""

from __future__ import annotations

import re

KINDS: dict[str, dict] = {
    "function": {
        "required": ["purpose", "inputs", "returns", "steps", "branches", "side_effects",
                     "errors_raised", "state", "not_covered"],
        "optional": ["summary", "does_not", "edge_cases", "thread_safety", "examples"],
        "symbols": "exactly one function or method",
    },
    "fact": {"required": ["statement"], "optional": ["summary"],
             "symbols": "one or more functions/files the fact is about"},
    "error": {"required": ["message", "cause", "fix_hint"], "optional": ["handled_by", "summary"],
              "symbols": "function(s) that raise or handle it (first = where it is raised)"},
    "bug": {"required": ["title", "symptom", "root_cause", "state"],
            "optional": ["fix", "commit", "workaround", "summary"],
            "symbols": "function(s) where the bug lives"},
    # How a feature is built across several functions: lets the next developer repeat it elsewhere
    # (e.g. "add modern reporting to a test") without re-deriving the steps or checking each library call.
    "howto": {"required": ["goal", "steps", "api", "example", "pitfalls"], "optional": ["summary"],
              "symbols": "the example implementation first, then the library functions it uses"},
}
BUG_STATES = ("open", "fixed", "wont_fix")
FIELD_LABELS = {
    "purpose": "purpose", "inputs": "inputs", "returns": "returns", "steps": "steps",
    "branches": "branches", "side_effects": "side effects", "errors_raised": "errors raised",
    "state": "state read/written", "edge_cases": "edge cases", "thread_safety": "thread safety / blocking",
    "examples": "examples", "not_covered": "not covered", "statement": "fact", "message": "error message",
    "cause": "cause", "fix_hint": "fix hint", "handled_by": "handled by", "title": "title",
    "symptom": "symptom", "root_cause": "root cause", "fix": "fix", "commit": "fix commit",
    "workaround": "workaround", "does_not": "does NOT", "goal": "goal",
    "api": "calls used (what each does, key arguments)", "example": "example implementation",
    "pitfalls": "pitfalls",
}
# Injected by the prompt hook on every step of the agent's turn, so keep it to what answers questions.
COMPACT_FUNCTION_FIELDS = ("calls", "purpose", "returns", "steps", "branches", "does_not",
                           "errors_raised", "side_effects")


def as_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "\n".join(as_text(x) for x in v)
    if isinstance(v, dict):
        return "\n".join(f"{k}: {as_text(x)}" for k, x in v.items())
    return str(v)


def empty(v) -> bool:
    return not as_text(v).strip()


def check_fields(kind: str, fields: dict) -> list[str]:
    """Hard errors: the note cannot be saved."""
    if kind not in KINDS:
        return [f"unknown kind {kind!r}; use one of {', '.join(KINDS)}"]
    errs = [f"missing required field '{f}' (write 'none' if it does not apply)"
            for f in KINDS[kind]["required"] if empty(fields.get(f))]
    if kind == "bug" and not empty(fields.get("state")) and str(fields["state"]).lower() not in BUG_STATES:
        errs.append(f"bug state must be one of {BUG_STATES}")
    if kind in KINDS and not errs and is_meta_note(fields):
        errs.append("this note describes how you answered (it cites saved notes or says it answered from them), "
                    "not the code; save only what the code does, or nothing when you learned nothing new")
    return errs


# Notes about the answering process ("answered from verified notes n_1234abcd") are noise: they match
# future questions and crowd out real cards.
_NOTE_ID = re.compile(r"(?<![A-Za-z0-9_])n_[0-9a-f]{8}(?![A-Za-z0-9_])")
_META = re.compile(r"\b(answered (from|using|via)|without re-?reading (the )?code|"
                   r"(verified|saved|codeknow) notes?)\b", re.I)


def is_meta_note(fields: dict) -> bool:
    text = "\n".join(as_text(v) for v in fields.values())
    return bool(_NOTE_ID.search(text) or _META.search(text))


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name.lower())}(?![A-Za-z0-9_])", text.lower()) is not None


def check_function_against_code(fields: dict, direct: dict, short) -> list[str]:
    """Soft issues: the card is saved but marked 'incomplete' and never served as verified."""
    text = "\n".join(as_text(v) for v in fields.values())
    issues = []
    raised_text = as_text(fields.get("errors_raised"))
    for exc in direct.get("raises", []):
        if not _mentions(raised_text, exc):
            issues.append(f"code raises {exc} but errors_raised does not mention it")
    for c in sorted(direct.get("callees_precise", [])):
        name = c.split("::")[-1].split(".")[-1]
        if name != "__init__" and not _mentions(text, name):
            issues.append(f"code calls {short(c)} but the card never mentions '{name}'")
    for k, c in sorted(direct.get("consts", {}).items()):
        name = k.split("::")[-1].split(".")[-1]
        if str((c or {}).get("v", "")).startswith(("logging.getLogger", "getLogger")):
            continue  # the module logger: naming it says nothing about behavior
        if not _mentions(text, name):
            issues.append(f"code depends on value {short(k)} but the card never mentions '{name}'")
    return issues


def title_for(kind: str, fields: dict, symbol_short: str) -> str:
    if kind == "function":
        return symbol_short
    if kind == "fact":
        return as_text(fields.get("statement"))[:100]
    if kind == "howto":
        return "How to " + re.sub(r"^(how to\s+)", "", as_text(fields.get("goal")).strip(), flags=re.I)[:100]
    if kind == "error":
        return as_text(fields.get("message"))[:100]
    return as_text(fields.get("title"))[:100]


def summary_for(kind: str, fields: dict) -> str:
    if not empty(fields.get("summary")):
        return as_text(fields["summary"])[:300]
    src = {"function": "purpose", "fact": "statement", "error": "cause", "bug": "symptom", "howto": "goal"}[kind]
    t = " ".join(as_text(fields.get(src)).split())
    m = re.match(r"(.{20,300}?[.!?])(\s|$)", t)
    return m.group(1) if m else t[:300]


def search_texts(kind: str, title: str, summary: str, fields: dict) -> list[tuple[str, str]]:
    if kind == "function":
        return [("summary", f"{title}: {summary}")]
    if kind == "fact":
        return [("summary", as_text(fields.get("statement")))]
    if kind == "howto":
        return [("summary", f"{title}: {summary}"),
                ("steps", f"{title}. " + " ".join(as_text(fields.get("steps")).split())[:1500])]
    if kind == "error":
        return [("error_message", as_text(fields.get("message"))),
                ("summary", f"{as_text(fields.get('message'))} - {as_text(fields.get('cause'))}")]
    return [("summary", f"{as_text(fields.get('title'))}: {as_text(fields.get('symptom'))}")]


def _fmt_value(v, indent: str) -> str:
    if isinstance(v, (list, tuple)):
        return "\n" + "\n".join(f"{indent}  {i + 1}. {as_text(x)}" for i, x in enumerate(v))
    t = as_text(v).strip()
    if "\n" in t:
        return "\n" + "\n".join(f"{indent}  {line}" for line in t.splitlines())
    return " " + t


def render_body(kind: str, body: dict, indent: str = "    ", compact: bool = False) -> str:
    # location is already in the note's header line
    if kind == "function":
        required = KINDS[kind]["required"]
        # 'does NOT' right after the branches: it is what stops an agent from re-checking a wrong premise
        order = ["signature", "calls", "called_by", "depends_on"] + required[:required.index("branches") + 1] \
            + ["does_not"] + required[required.index("branches") + 1:] \
            + [f for f in KINDS[kind]["optional"] if f != "does_not"]
        if compact:
            order = [f for f in order if f in COMPACT_FUNCTION_FIELDS]
    else:
        order = KINDS[kind]["required"] + KINDS[kind]["optional"]
    lines = []
    for f in order:
        if f in ("summary",) or empty(body.get(f)):
            continue
        if kind == "function" and f == "not_covered":
            continue  # rendered separately
        label = FIELD_LABELS.get(f, f.replace("_", " "))
        lines.append(f"{indent}{label}:{_fmt_value(body[f], indent)}")
    return "\n".join(lines)
