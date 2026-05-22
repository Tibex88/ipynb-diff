"""
Colab Notebook Diff Tool
Compares a base notebook against one or more notebooks and generates
a self-contained HTML report with side-by-side per-cell diffs.

CONFIGURATION — edit the two variables below, then run:
    ./venv/bin/python nbdiff.py
"""

# ── CONFIG ────────────────────────────────────────────────────────────────────

# Base notebook: a Colab share URL, a Google Drive file URL, or a local path.
BASE_NOTEBOOK = "https://colab.research.google.com/drive/1T5IUFElvHSJnPij4ZQh9kSaa8JT-o6c0?usp=sharing#scrollTo=yylLSgvuML0q"

# Notebooks to compare against the base (same URL/path formats as above).
COMPARE_NOTEBOOKS = [
    "https://github.com/nursu79/kratos-app/blob/main/quantale_submission.ipynb",
    "https://colab.research.google.com/drive/1yn9akyUznWvxsgBDyLfP3GxVlwHWS-3w?usp=sharing",
    "https://colab.research.google.com/drive/1woOlFD0Apz7Eg8kXse4DPGfFnE-bhl1j?usp=sharing",
    "https://colab.research.google.com/drive/1PwuexJextOhgRsV87YPShoZqzmtla8ps",
    "https://colab.research.google.com/drive/120AmDkesCBBVNM-VWa3IvQfhj5ewnGIg#scrollTo=jxPp0ptuR_C9",
    "https://colab.research.google.com/drive/1JobiuOEHH88879q4Yzqa7N5ZzoipVZVT",
    "https://colab.research.google.com/drive/1oWkrbqPo1fe-vIdswsfg3zmsIVdrSVfJ?usp=sharing",
    "https://colab.research.google.com/drive/19boiZ1HpPcIsbiqt8HT0u3lXAUdl0_44?usp=sharing",
    "https://colab.research.google.com/drive/1TWazoFAd-rzGR4OXiQ_RujDMN4Tq0l6h?usp=sharing",
]

# Output HTML file
OUTPUT_FILE = "diff_report.html"

# Anthropic API key for the Analysis tab (AI-powered insights).
# Leave empty to skip semantic analysis and show structural checks only.
ANTHROPIC_API_KEY = ""

# ── END CONFIG ────────────────────────────────────────────────────────────────

import sys
import json
import os
import re
import ast
import difflib
import urllib.request
import pathlib

try:
    import requests as _requests
    _HAS_REQUESTS = True
except ImportError:
    _HAS_REQUESTS = False

try:
    import nbformat
    from pygments import highlight
    from pygments.lexers import PythonLexer, TextLexer
    from pygments.formatters import HtmlFormatter
except ImportError:
    sys.exit("Missing dependencies. Run: ./venv/bin/pip install requests pygments nbformat")


# ── Notebook loading ──────────────────────────────────────────────────────────

def colab_url_to_download(url: str) -> str:
    """Convert a Colab, Drive, or GitHub blob URL to a direct download URL."""
    # https://github.com/USER/REPO/blob/BRANCH/path/to/file.ipynb
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)", url)
    if m:
        return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}"
    # https://colab.research.google.com/drive/FILE_ID
    m = re.search(r"colab\.research\.google\.com/drive/([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    # https://drive.google.com/file/d/FILE_ID/...
    m = re.search(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    # https://drive.google.com/open?id=FILE_ID
    m = re.search(r"[?&]id=([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    return url  # return as-is; might already be a raw URL


def _gdrive_file_id(url: str) -> str | None:
    """Extract a Google Drive file ID from a Colab/Drive URL, or None."""
    m = re.search(r"colab\.research\.google\.com/drive/([A-Za-z0-9_-]+)", url)
    if m:
        return m.group(1)
    m = re.search(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", url)
    if m:
        return m.group(1)
    return None


def _fetch_gdrive(file_id: str) -> str:
    """Download a Google Drive file, handling the large-file confirmation page."""
    session = _requests.Session()
    download_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    resp = session.get(download_url, timeout=30)
    resp.raise_for_status()
    content_type = resp.headers.get("Content-Type", "")
    if "html" in content_type:
        # Large-file virus-scan warning — extract confirmation token and retry
        token_m = re.search(r'confirm=([0-9A-Za-z_\-]+)&amp;id=', resp.text)
        if not token_m:
            token_m = re.search(r'"confirm","([^"]+)"', resp.text)
        if not token_m:
            token_m = re.search(r'confirm=([^&"]+)', resp.text)
        if token_m:
            confirm = token_m.group(1)
            resp = session.get(
                f"https://drive.google.com/uc?export=download&confirm={confirm}&id={file_id}",
                timeout=60,
            )
            resp.raise_for_status()
        else:
            raise RuntimeError(
                f"Google Drive returned HTML for file {file_id}. "
                "The notebook may not be publicly shared (set sharing to 'Anyone with the link')."
            )
    filename = _filename_from_headers(resp.headers)
    return resp.text, filename


def _filename_from_headers(headers) -> str:
    """Extract filename from Content-Disposition header, or return empty string."""
    cd = headers.get("Content-Disposition", "")
    # filename*=UTF-8''encoded_name takes priority
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd)
    if m:
        try:
            from urllib.parse import unquote
            return unquote(m.group(1))
        except Exception:
            pass
    m = re.search(r'filename="([^"]+)"', cd)
    if m:
        return m.group(1)
    m = re.search(r"filename=([^\s;]+)", cd)
    if m:
        return m.group(1)
    return ""


def load_notebook(source: str) -> tuple[nbformat.NotebookNode, str]:
    """Load a notebook. Returns (notebook, drive_filename_or_empty)."""
    if source.startswith("http://") or source.startswith("https://"):
        file_id = _gdrive_file_id(source)
        if file_id and _HAS_REQUESTS:
            print(f"  Fetching Drive file: {file_id}")
            raw, drive_name = _fetch_gdrive(file_id)
        else:
            download_url = colab_url_to_download(source)
            print(f"  Fetching: {download_url}")
            with urllib.request.urlopen(download_url) as resp:
                raw = resp.read().decode("utf-8")
                drive_name = _filename_from_headers(resp.headers)
        try:
            return nbformat.reads(raw, as_version=4), drive_name
        except Exception:
            preview = raw[:200].replace("\n", " ")
            raise RuntimeError(
                f"Could not parse notebook from {source!r}.\n"
                f"Response preview: {preview!r}\n"
                "Check that the notebook is publicly shared ('Anyone with the link')."
            )
    else:
        path = pathlib.Path(source)
        if not path.exists():
            sys.exit(f"File not found: {source}")
        return nbformat.read(path, as_version=4), path.name


def notebook_label(source: str) -> str:
    if source.startswith("http"):
        m = re.match(r"https://github\.com/([^/]+)/([^/]+)/blob/[^/]+/(.+)", source)
        if m:
            return f"{m.group(1)}/{m.group(2)} — {m.group(3).split('/')[-1]}"
        return source.split("?")[0].split("#")[0].rstrip("/").split("/")[-1]
    return pathlib.Path(source).name


def notebook_title(nb: nbformat.NotebookNode, source: str, drive_name: str = "") -> str:
    """Return the human-readable notebook name.
    Priority: Drive filename → colab metadata name → first H1/H2 → URL label.
    """
    if drive_name:
        return drive_name

    meta = nb.get("metadata", {})
    name = (
        meta.get("colab", {}).get("name")
        or meta.get("name")
        or meta.get("title")
    )
    if name and not re.match(r'^[A-Za-z0-9_-]{20,}$', name):
        return name.strip()

    for cell in nb.cells:
        if cell.cell_type != "markdown":
            continue
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(src)
        m = re.search(r'^#{1,2}\s+(.+)', src, re.MULTILINE)
        if m:
            return m.group(1).strip()

    return notebook_label(source)


# ── Cell extraction ───────────────────────────────────────────────────────────

def cells_from_notebook(nb: nbformat.NotebookNode) -> list[dict]:
    out = []
    for i, cell in enumerate(nb.cells):
        source = cell.get("source", "")
        if isinstance(source, list):
            source = "".join(source)
        out.append({
            "index": i,
            "type": cell.cell_type,
            "source": source,
        })
    return out


TARGET_FUNCTIONS = {"build_permission_quantale"}


def extract_symbols(cells: list[dict]) -> dict[str, str]:
    """Extract top-level classes and TARGET_FUNCTIONS from all code cells.
    Returns {symbol_name: source_text}. Last definition per name wins.
    """
    symbols: dict[str, str] = {}
    for cell in cells:
        if cell["type"] != "code" or not cell["source"].strip():
            continue
        try:
            tree = ast.parse(cell["source"])
        except SyntaxError:
            continue
        lines = cell["source"].splitlines(keepends=True)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                src = "".join(lines[node.lineno - 1 : node.end_lineno])
                symbols[node.name] = src
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in TARGET_FUNCTIONS:
                    src = "".join(lines[node.lineno - 1 : node.end_lineno])
                    symbols[node.name] = src
    return symbols


# ── Analysis engine ───────────────────────────────────────────────────────────

# Structural requirements per symbol: list of (label, regex_pattern)
STRUCTURAL_REQUIREMENTS: dict[str, list[tuple[str, str]]] = {
    "FiniteSet": [
        ("Has element storage",         r"elements|__iter__|__len__|self\._"),
        ("Has membership test",         r"__contains__|\.contains|in self\.|def __contains__"),
    ],
    "BinaryRelation": [
        ("Has relation pairs",          r"pairs|relation|edges|tuples|self\._"),
        ("Has membership check",        r"__contains__|contains|def __contains__"),
    ],
    "Poset": [
        ("Has order relation (leq/≤)",  r"def leq|def __le__|def less_equal|\.leq\b"),
        ("Checks reflexivity",          r"reflexiv|is_reflexive|leq.*self.*self"),
        ("Checks antisymmetry",         r"antisymm|is_antisymm"),
        ("Checks transitivity",         r"transitiv|is_transitive"),
    ],
    "Lattice": [
        ("Has meet (∧/inf)",            r"def meet|def inf\b|def __and__|\.meet\("),
        ("Has join (∨/sup)",            r"def join|def sup\b|def __or__|\.join\("),
    ],
    "CompleteLattice": [
        ("Has bottom element (⊥)",      r"bottom|zero\b|least\b|__bottom__|_bottom"),
        ("Has top element (⊤)",         r"\btop\b|one\b|greatest|__top__|_top"),
        ("Has arbitrary join/sup",      r"def sup|def join|def arbitrary"),
    ],
    "MonoidMixin": [
        ("Has binary operation (·)",    r"def __mul__|def multiply|def compose|def op\b|def product"),
        ("Has identity element",        r"identity|unit\b|neutral|self\.one\b|\.identity\b"),
    ],
    "Quantale": [
        ("Uses CompleteLattice",        r"CompleteLattice|complete_lattice|super\(\)"),
        ("Has monoid operation",        r"def __mul__|MonoidMixin|def multiply|def compose"),
        ("Has distributivity",          r"distribut|sup.*mul|mul.*sup|join.*prod|prod.*join"),
    ],
    "ResiduatedQuantale": [
        ("Has left residual (a\\\\b)",  r"left_residu|left_div|ldiv|rquot|imply_left|def.*resid"),
        ("Has right residual (b/a)",    r"right_residu|right_div|rdiv|lquot|imply_right"),
    ],
    "build_permission_quantale": [
        ("Returns a quantale object",   r"return.*[Qq]uantale|return.*quant"),
        ("Defines permission elements", r"permission|FiniteSet|elements|actions|roles|resource"),
    ],
}


def check_structural_validity(name: str, src: str) -> list[dict]:
    """Return list of {label, ok, pattern} for each requirement of this symbol."""
    reqs = STRUCTURAL_REQUIREMENTS.get(name, [])
    if not reqs:
        return [{"label": "No requirements defined", "ok": True, "pattern": ""}]
    return [
        {"label": label, "ok": bool(re.search(pat, src, re.IGNORECASE)), "pattern": pat}
        for label, pat in reqs
    ]


def find_verification_methods(syms: dict[str, str]) -> dict[str, dict[str, str]]:
    """Extract validation/verification method bodies from class source.
    Returns {class_name: {method_name: source_snippet}}
    """
    result: dict[str, dict[str, str]] = {}
    for sym_name, src in syms.items():
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        lines = src.splitlines(keepends=True)
        methods: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                n = node.name.lower()
                if any(kw in n for kw in ("is_", "check", "verify", "valid", "assert")):
                    snippet = "".join(lines[node.lineno - 1 : node.end_lineno])
                    methods[node.name] = snippet
        if methods:
            result[sym_name] = methods
    return result


# ── Pre-computed semantic analysis ────────────────────────────────────────────
# Written by Claude from direct code inspection of each notebook's diffs.
# Used as the fallback when no ANTHROPIC_API_KEY is set.

_BUILTIN_ANALYSIS: dict[str, dict] = {
    "Quantale Training Submission": {
        "set_analysis": {
            "elements":   ["blocked", "limited", "standard", "elevated", "unlimited"],
            "order":      "Total order (chain)",
            "operation":  "⊗ = meet (min) — combining two rate limits gives the more restrictive",
            "unit":       "unlimited (top element)",
            "intended":   "Cloud API gateway rate-limit delegation in microservice architectures. "
                          "The right residual answers: given a service with rate limit a and a "
                          "downstream budget cap c, what is the maximum rate it can safely delegate?",
            "flag":       None,
        },
        "domain_title": "Lean Quantale Framework",
        "domain_meaning": (
            "This notebook distils the quantale hierarchy to its operational core — "
            "the structures that do the computation, stripped of explanatory scaffolding. "
            "In quantale terms it asks: what is the bare minimum needed to express "
            "ordered, non-commutative composition?"
        ),
        "contribution": (
            "The student aggressively pruned docstrings and commentary to isolate what "
            "the code actually does from what it says about itself. By removing "
            "is_commutative, is_idempotent, and is_integral, they narrowed the lens to "
            "the asymmetric compositional core — keeping only the machinery that handles "
            "directed, non-symmetric composition without assuming extra algebraic niceties. "
            "The missing build_permission_quantale suggests the domain application was left "
            "as an open exercise."
        ),
        "monoid_type": "Non-commutative composition monoid",
        "order_type": "poset",
        "order_note": (
            "Reflexivity, antisymmetry, and transitivity are all validated at construction "
            "time via _validate(); no totality claim is made, so incomparable pairs are allowed."
        ),
    },
    "Olit_oljira_kenea.ipynb": {
        "set_analysis": {
            "elements":   ["raw", "researched", "structured", "drafted", "refined", "published"],
            "order":      "Total order (chain)",
            "operation":  "⊗ = meet (min) — combining two stages yields the most constrained shared processing level",
            "unit":       "published (top element)",
            "intended":   "AI content pipeline workflow — each stage represents a progressively more refined "
                          "state of content. The residual answers: given content at stage a and a publication "
                          "ceiling c, what is the highest stage a piece can be processed to?",
            "flag":       None,
        },
        "domain_title": "Base Quantale Reference",
        "domain_meaning": (
            "The base quantale framework models ordered composition — any domain where "
            "combining things has direction and the results can be ranked. Without a specific "
            "application layer, it remains a general algebraic scaffold waiting to be grounded."
        ),
        "contribution": (
            "This student preserved the reference implementation exactly, treating it as a "
            "stable foundation to study rather than extend. The notebook is a clean baseline — "
            "an honest statement that the underlying structure was understood as given, and "
            "the domain application (build_permission_quantale) was not yet attempted."
        ),
        "monoid_type": "Generic composition monoid",
        "order_type": "poset",
        "order_note": (
            "Partial order enforced at construction; the three poset axioms are validated "
            "and incomparable elements are explicitly permitted by the design."
        ),
    },
    "Abel-Tesfa.ipynb": {
        "set_analysis": {
            "elements":   ["halted", "paper_trade", "micro_lot", "full_risk"],
            "order":      "Poset — demo queries show paper_trade and micro_lot may be incomparable",
            "operation":  "⊗ = meet — composing two risk states yields the more cautious",
            "unit":       "full_risk (top element)",
            "intended":   "Algorithmic forex trading risk-state management. Risk states represent "
                          "exposure levels; the residual answers what maximum downstream risk a "
                          "strategy can take on given an overall drawdown budget.",
            "flag":       ("warning",
                           "Demo queries test comparability of paper_trade and micro_lot — if these "
                           "are incomparable in the order, meet-as-⊗ would break distributivity. "
                           "Verify that the closure produces a total chain before relying on the quantale axioms."),
        },
        "domain_title": "Base Quantale Reference",
        "domain_meaning": (
            "The base quantale framework models ordered composition — any domain where "
            "combining things has direction and the results can be ranked. Without a specific "
            "application layer, it remains a general algebraic scaffold waiting to be grounded."
        ),
        "contribution": (
            "This student preserved the reference implementation exactly, treating it as a "
            "stable foundation. The notebook is a clean baseline — an honest statement that "
            "the underlying structure was understood as given, and the domain application "
            "(build_permission_quantale) was not yet attempted."
        ),
        "monoid_type": "Generic composition monoid",
        "order_type": "poset",
        "order_note": (
            "Partial order enforced at construction; all three poset axioms validated, "
            "no totality assumed."
        ),
    },
    "BinyamAbrha.ipynb": {
        "set_analysis": {
            "elements":   ["none", "read", "append", "write", "admin"],
            "order":      "Total order (chain) — identical to the base training example",
            "operation":  "⊗ = meet (min) — composing clearance levels gives the stricter",
            "unit":       "admin (top element)",
            "intended":   "Security clearance and compartment access control. The function is "
                          "renamed build_clearance_quantale() but the underlying set, order, "
                          "and operation are copied verbatim from the training notebook.",
            "flag":       ("warning",
                           "The element set {none, read, append, write, admin} is identical to the "
                           "training example. The assignment verifier in the Quantale Training "
                           "Submission notebook explicitly asserts MY_SET != TRAINING_ELEMENTS — "
                           "this submission would fail that check."),
        },
        "domain_title": "Base Quantale Reference",
        "domain_meaning": (
            "The base quantale framework models ordered composition — any domain where "
            "combining things has direction and the results can be ranked. Without a specific "
            "application layer, it remains a general algebraic scaffold waiting to be grounded."
        ),
        "contribution": (
            "This student preserved the reference implementation exactly, treating it as a "
            "stable foundation. The notebook represents an unmodified study of the base "
            "hierarchy — build_permission_quantale is absent, suggesting the application "
            "domain was not yet defined."
        ),
        "monoid_type": "Generic composition monoid",
        "order_type": "poset",
        "order_note": (
            "Partial order enforced at construction; all three poset axioms validated, "
            "no totality assumed."
        ),
    },
    "Eyasu-Trust Propagation.ipynb": {
        "set_analysis": {
            "elements":   ["untrusted", "acquaintance", "colleague", "friend", "vouched"],
            "order":      "Total order (chain)",
            "operation":  "⊗ = meet (lat.meet) — composing two trust levels yields the weaker relationship",
            "unit":       "vouched (top element)",
            "intended":   "Social network trust propagation — trust levels model how much confidence "
                          "you place in someone based on relationship type. The residual answers: "
                          "given that agent A has trust level a and the outcome must stay within c, "
                          "what is the maximum trust level A can extend to a third party?",
            "flag":       None,
        },
        "domain_title": "Trust Propagation Networks",
        "domain_meaning": (
            "Trust propagation maps naturally onto quantales — the monoid operation models "
            "how trust composes when passed through intermediaries, and the complete lattice "
            "captures a hierarchy of trust levels from none to absolute. The residuals become "
            "the precise answer to 'what is the maximum trust I can safely delegate?'"
        ),
        "contribution": (
            "Though the code is unchanged from the base, the notebook title signals a clear "
            "intended application: a quantale where elements are trust scores and monoidal "
            "composition models how trust flows and attenuates through a chain of agents. "
            "The absent build function is exactly where a trust domain — defining agents, "
            "trust scores, and a composition rule like min-trust or product — would crystallise "
            "the structure into something runnable."
        ),
        "monoid_type": "Trust-composition monoid (min or product)",
        "order_type": "poset",
        "order_note": (
            "Trust levels form a partial order — some trust relationships are orthogonal and "
            "not directly comparable, so a total ranking is not assumed."
        ),
    },
    "ShalomArbsie.ipynb": {
        "set_analysis": {
            "elements":   ["blocked", "over_budget", "behind_schedule", "healthy", "success"],
            "order":      "Intended as a diamond/branching poset — over_budget and behind_schedule "
                          "are incomparable siblings, both above blocked and both below healthy",
            "operation":  "⊗ = meet (min), unit = success (top)",
            "intended":   "Project dependency risk assessment — risk states represent project health. "
                          "The residual answers: given a project at risk level a and a portfolio "
                          "budget cap c, what is the worst risk it can absorb without breaching c?",
            "flag":       ("error",
                           "The docstring explicitly warns: 'Incomparable branches break "
                           "left-distributivity: a⊗(b⋁c) ≠ (a⊗b)⋁(a⊗c) when b,c are incomparable' "
                           "— then defines exactly such a structure with over_budget ∥ behind_schedule. "
                           "Using meet as ⊗ on this lattice violates the quantale distributivity axiom. "
                           "The _validate_quantale() call would raise an AssertionError at runtime."),
        },
        "domain_title": "Base Quantale Reference",
        "domain_meaning": (
            "The base quantale framework models ordered composition — any domain where "
            "combining things has direction and the results can be ranked. Without a specific "
            "application layer, it remains a general algebraic scaffold."
        ),
        "contribution": (
            "This student's notebook is functionally identical to the base — a whitespace "
            "adjustment in BinaryRelation is the only detectable change. It reads as a "
            "careful study of the reference structure, with build_permission_quantale left "
            "unimplemented."
        ),
        "monoid_type": "Generic composition monoid",
        "order_type": "poset",
        "order_note": (
            "Partial order enforced at construction; all three axioms validated, "
            "no totality assumed."
        ),
    },
    "Atnatewos's Quantales.ipynb": {
        "set_analysis": {
            "elements":   ["beginner", "intermediate", "advanced", "master", "grandmaster"],
            "order":      "Total order (chain) — strict skill progression",
            "operation":  "⊗ = meet — when two skill levels interact, the weaker is the limiting factor",
            "unit":       "grandmaster (top element)",
            "intended":   "Chess skill level composition and training ceiling. can_do(role, required) "
                          "checks if a player's skill meets the threshold. max_trainable_level answers: "
                          "given a coach at level a and a training programme capped at c, what is the "
                          "highest level a student can realistically reach?",
            "flag":       None,
        },
        "domain_title": "Skill Level Progression",
        "domain_meaning": (
            "In this domain the quantale's ordered set represents skill or competency grades, "
            "and the monoidal operation captures how skills compound through practice or "
            "collaboration. The residuals answer 'given what you can already do, how far can "
            "you be trained?' — framing the Galois connection as a ceiling on growth."
        ),
        "contribution": (
            "Atnatewos reframes the permission vocabulary into a training and skill progression "
            "context — permissions become skills, delegation becomes mentorship "
            "(max_trainable_level), and the role-based composition becomes a model of skill "
            "combination. The key conceptual move is the flip in can_do: changing "
            "le(role, required) to le(required, role) corrects the direction — to do something "
            "your skill must be at or above the threshold, not below it. It is a small change "
            "that carries the entire semantics of the domain."
        ),
        "monoid_type": "Skill-composition monoid",
        "order_type": "poset",
        "order_note": (
            "Skills form a partial order — some competencies are orthogonal and not directly "
            "comparable, and no total ranking across all skill types is imposed."
        ),
    },
    "zerubabel.ipynb": {
        "set_analysis": {
            "elements":   ["heal", "fire", "stealth", "shield", "ultimate"],
            "order":      "Total order (chain) — ultimate dominates all, each skill implies those below it",
            "operation":  "⊗ = meet — combining capabilities gives the weaker; weakest link governs",
            "unit":       "ultimate (top element)",
            "intended":   "RPG capability reasoning engine — skills are ordered by dominance. "
                          "An environment layer (anti_magic, holy_temple, cursed_arena) blocks "
                          "specific skills, and evaluate_build() computes effective strength as "
                          "the fraction of unblocked skills. The residual answers: given you have "
                          "capability fire and must stay within shield-level, what is the strongest "
                          "additional skill you can safely combine?",
            "flag":       None,
        },
        "domain_title": "Base Quantale Reference",
        "domain_meaning": (
            "The base quantale framework models ordered composition — any domain where "
            "combining things has direction and the results can be ranked. Without a specific "
            "application layer, it remains a general algebraic scaffold."
        ),
        "contribution": (
            "This student preserved the reference implementation without modification. "
            "The notebook is a clean baseline — build_permission_quantale is absent, "
            "suggesting the application domain was not yet defined or submitted separately."
        ),
        "monoid_type": "Generic composition monoid",
        "order_type": "poset",
        "order_note": (
            "Partial order enforced at construction; all three axioms validated, "
            "no totality assumed."
        ),
    },
    "Haregework.ipynb": {
        "set_analysis": {
            "elements":   ["sandbox", "experimental", "restricted", "supervised", "certified", "unrestricted"],
            "order":      "Total order (chain, explicitly noted) — each tier strictly implies all below it",
            "operation":  "⊗ = meet — composing AI pipeline components gives the weakest safety tier; "
                          "weakest link governs the whole system",
            "unit":       "unrestricted (top element)",
            "intended":   "AI model deployment safety authorization — tiers represent validation rigour "
                          "from isolated sandbox testing through full autonomous production. A certified "
                          "orchestrator calling an experimental sub-model produces an experimental "
                          "pipeline. The residual answers: given a pipeline at safety level a and a "
                          "regulatory ceiling c, what is the highest-risk component that can be "
                          "safely added without breaching compliance?",
            "flag":       None,
        },
        "domain_title": "Type-Erased Quantale Kernel",
        "domain_meaning": (
            "By stripping Python's generic type annotations, this student asks what a "
            "quantale looks like when freed from static typing — the mathematical structure "
            "stays intact while the implementation becomes dynamically flexible, able to hold "
            "heterogeneous element types without ceremony."
        ),
        "contribution": (
            "Haregework refactored toward density and flexibility — collapsing multi-line "
            "methods to single-liners, dropping all Generic[T] type parameters, and inlining "
            "validation directly into __init__ rather than delegating to _validate(). The most "
            "telling addition is _MonoidCheck: a standalone class that pulls the monoid axiom "
            "verifier out of the inheritance chain and makes it independently instantiable, "
            "signalling a testing-first mindset where the algebraic constraints are treated as "
            "separate, checkable contracts rather than embedded guards."
        ),
        "monoid_type": "Dynamically-typed composition monoid",
        "order_type": "poset",
        "order_note": (
            "Poset validation is inlined into __init__ rather than delegated to _validate(), "
            "making it structurally equivalent to the base but less separable as a concern."
        ),
    },
}


def _diff_summary_for_prompt(base_syms: dict[str, str], cmp_syms: dict[str, str]) -> str:
    """Produce a compact diff summary suitable for sending to the API."""
    lines = []
    all_names = list(dict.fromkeys(list(base_syms) + list(cmp_syms)))
    for name in all_names:
        b, c = base_syms.get(name, ""), cmp_syms.get(name, "")
        if b == c:
            lines.append(f"• {name}: unchanged")
        elif not c:
            lines.append(f"• {name}: REMOVED in comparison")
        elif not b:
            lines.append(f"• {name}: ADDED in comparison (not in base)")
        else:
            # Count changed lines
            bl, cl = b.splitlines(), c.splitlines()
            sm = difflib.SequenceMatcher(None, bl, cl)
            adds = sum(j2-j1 for _, _, _, j1, j2 in sm.get_opcodes() if _ in ("insert","replace"))
            dels = sum(i2-i1 for _, i1, i2, _, _ in sm.get_opcodes() if _ in ("delete","replace"))
            lines.append(f"• {name}: modified (+{adds} lines, -{dels} lines)")
            # Include the first changed method if possible
            try:
                bt = ast.parse(b); ct = ast.parse(c)
                bm = {n.name: n for n in ast.walk(bt) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                for cn in ast.walk(ct):
                    if isinstance(cn, (ast.FunctionDef, ast.AsyncFunctionDef)) and cn.name in bm:
                        cs = c.splitlines()
                        bs = b.splitlines()
                        csrc = "\n".join(cs[cn.lineno-1:cn.end_lineno])[:300]
                        bsrc = "\n".join(bs[bm[cn.name].lineno-1:bm[cn.name].end_lineno])[:300]
                        if csrc != bsrc:
                            lines.append(f"  Changed method {cn.name}:\n  BASE:\n{bsrc}\n  CMP:\n{csrc}")
                            break
            except Exception:
                pass
    return "\n".join(lines)


def analyze_semantics(cmp_title: str, base_syms: dict[str, str],
                      cmp_syms: dict[str, str], api_key: str) -> dict:
    """Return semantic analysis for this notebook.
    Priority: builtin pre-computed analysis → Claude API → empty dict.
    """
    # 1. Check pre-computed analysis by title (exact or stem match)
    for key_name, analysis in _BUILTIN_ANALYSIS.items():
        if (cmp_title == key_name
                or cmp_title.rstrip(".ipynb") == key_name.rstrip(".ipynb")
                or pathlib.Path(cmp_title).stem == pathlib.Path(key_name).stem):
            print(f"  [analysis] Using pre-computed analysis.")
            return analysis

    # 2. Fall back to API if a key is available
    try:
        import anthropic
    except ImportError:
        return {}

    key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        return {}

    diff_summary = _diff_summary_for_prompt(base_syms, cmp_syms)
    base_names   = ", ".join(base_syms.keys()) or "none"
    cmp_names    = ", ".join(cmp_syms.keys())  or "none"

    prompt = f"""You are reviewing a student's Python notebook implementing quantale theory.

Notebook: "{cmp_title}"
Base defines: {base_names}
Student defines: {cmp_names}

Change summary:
{diff_summary}

Reply with ONLY valid JSON, no markdown fences, exactly this schema:
{{
  "domain_title": "3-6 word title describing the mathematical/application domain",
  "domain_meaning": "2-3 sentences: what this domain means expressed through quantales. Conceptual, not code-level.",
  "contribution": "2-3 sentences describing what this student's version expresses or contributes. Write it as a story, not a code review. If changes are minor, describe what the baseline represents for them.",
  "monoid_type": "Short label for the monoid structure, e.g. 'join-completion monoid' or 'composition monoid'",
  "order_type": "poset OR total_order OR neither",
  "order_note": "One sentence on what the ordering structure captures"
}}"""

    try:
        client = anthropic.Anthropic(api_key=key)
        resp = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = resp.content[0].text.strip()
        # strip accidental markdown fences
        raw = re.sub(r"^```json\s*|^```\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
        return json.loads(raw)
    except Exception as e:
        print(f"  [analysis] API call failed: {e}")
        return {}


# ── Text export ───────────────────────────────────────────────────────────────

_W = 72  # text column width

def _hr(char="─", width=_W): return char * width
def _section(title): return f"\n{_hr('═')}\n  {title}\n{_hr('═')}\n"
def _subsection(title): return f"\n{_hr('─')}\n  {title}\n{_hr('─')}\n"
def _wrap(text, indent=0, width=_W):
    import textwrap
    return textwrap.fill(text, width=width, initial_indent=" "*indent,
                         subsequent_indent=" "*indent)


def _text_unified_diff(base_src: str, cmp_src: str, label_a="BASE", label_b="COMPARISON") -> str:
    if base_src == cmp_src:
        return "  (unchanged)\n"
    bl = base_src.splitlines(keepends=True) if base_src else []
    cl = cmp_src.splitlines(keepends=True)  if cmp_src  else []
    lines = list(difflib.unified_diff(bl, cl, fromfile=label_a, tofile=label_b, lineterm=""))
    if not lines:
        return "  (no textual difference)\n"
    return "".join(f"  {l}\n" if not l.startswith(("---","+++","@@")) else f"{l}\n"
                   for l in lines)


def build_text_export(base_title: str, panels_data: list[dict]) -> str:
    """Build the full plain-text report from all panel data dicts."""
    import datetime
    lines = []
    lines.append(_hr("="))
    lines.append(f"  NOTEBOOK DIFF REPORT")
    lines.append(f"  Base:      {base_title}")
    lines.append(f"  Generated: {datetime.date.today()}")
    lines.append(_hr("="))

    for i, pd in enumerate(panels_data):
        cmp_title   = pd["cmp_title"]
        base_ttl    = pd["base_title"]
        cmp_url     = pd["cmp_url"]
        diffs       = pd["diffs"]
        base_syms   = pd["base_syms"]
        cmp_syms    = pd["cmp_syms"]
        semantics   = pd.get("semantics") or {}
        verification= pd.get("verification") or {}
        error       = pd.get("error")

        lines.append(_section(f"[{i+1}]  {cmp_title}"))
        lines.append(f"  Base:       {base_ttl}")
        lines.append(f"  Comparing:  {cmp_title}")
        if cmp_url:
            lines.append(f"  URL:        {cmp_url}")

        if error:
            lines.append(f"\n  ⛔  Could not load: {error}\n")
            continue

        # ── Analysis ────────────────────────────────────────────────────
        if semantics:
            lines.append(_subsection("ANALYSIS"))
            sa = semantics.get("set_analysis") or {}

            lines.append(f"  Domain Title : {semantics.get('domain_title','')}")
            lines.append(f"  Order Type   : {semantics.get('order_type','')}")
            lines.append(f"  Order Note   : {semantics.get('order_note','')}")
            lines.append(f"  Monoid Type  : {semantics.get('monoid_type','')}")
            lines.append("")
            lines.append("  Domain Meaning:")
            lines.append(_wrap(semantics.get("domain_meaning",""), indent=4))
            lines.append("")
            lines.append("  Contribution:")
            lines.append(_wrap(semantics.get("contribution",""), indent=4))

            if sa:
                lines.append("")
                lines.append("  Set & Application:")
                elems = " < ".join(sa.get("elements", []))
                lines.append(f"    Elements Q : {elems}")
                lines.append(f"    Order      : {sa.get('order','')}")
                lines.append(f"    Operation  : {sa.get('operation','')}")
                lines.append(f"    Unit       : {sa.get('unit','')}")
                lines.append("")
                lines.append("    Intended Application:")
                lines.append(_wrap(sa.get("intended",""), indent=6))
                flag = sa.get("flag")
                if flag:
                    ftype, fmsg = flag
                    prefix = "⛔ STRUCTURAL VIOLATION" if ftype == "error" else "⚠  NOTE"
                    lines.append(f"\n    {prefix}:")
                    lines.append(_wrap(fmsg, indent=6))

            # structural validity table
            lines.append("")
            lines.append("  Structural Validity:")
            all_sym_names = list(dict.fromkeys(list(base_syms) + list(cmp_syms)))
            for name in all_sym_names:
                src    = cmp_syms.get(name) or base_syms.get(name, "")
                checks = check_structural_validity(name, src)
                ok_all = all(c["ok"] for c in checks)
                present = name in cmp_syms
                icon   = "✓" if (ok_all and present) else ("⚠" if present else "✗")
                note   = ("All criteria met" if ok_all and present
                          else ("Not in this notebook" if not present
                                else ", ".join(c["label"] for c in checks if not c["ok"])))
                lines.append(f"    {icon}  {name:<30s}  {note}")

            # verification methods
            if verification:
                lines.append("")
                lines.append("  Where Constraints Are Verified:")
                for cls_name, methods in verification.items():
                    if cls_name not in cmp_syms:
                        continue
                    for meth_name, meth_src in methods.items():
                        lines.append(f"\n    {cls_name}.{meth_name}:")
                        for ln in meth_src.splitlines():
                            lines.append(f"      {ln}")

        # ── Cell by Cell ────────────────────────────────────────────────
        lines.append(_subsection("CELL BY CELL DIFF"))
        counts = {"changed": 0, "added": 0, "removed": 0, "unchanged": 0}
        for d in diffs:
            counts[d["status"]] += 1
        summary = "  " + "  ".join(f"{v} {k}" for k, v in counts.items() if v)
        lines.append(summary + "\n")

        for d in diffs:
            st = d["status"].upper()
            lines.append(f"  Cell {d['index']+1} [{d['type']}] — {st}")
            if d["status"] == "unchanged":
                lines.append("  (unchanged)\n")
            else:
                lines.append(_text_unified_diff(d["base_src"], d["cmp_src"]))

        # ── Classes & Functions ─────────────────────────────────────────
        lines.append(_subsection("CLASSES & FUNCTIONS DIFF"))
        ordered_syms = list(dict.fromkeys(list(base_syms) + list(cmp_syms)))
        for name in ordered_syms:
            b = base_syms.get(name, "")
            c = cmp_syms.get(name, "")
            if b == c:
                st = "unchanged"
            elif not c:
                st = "missing in comparison"
            elif not b:
                st = "added (not in base)"
            else:
                st = "changed"
            lines.append(f"  [{name}] — {st}")
            if st not in ("unchanged", "missing in comparison"):
                lines.append(_text_unified_diff(b, c))
            elif st == "missing in comparison":
                lines.append("")

    lines.append(f"\n{_hr('=')}\n  END OF REPORT\n{_hr('=')}\n")
    return "\n".join(lines)


# ── Diff logic ────────────────────────────────────────────────────────────────

def compute_cell_diffs(base_cells: list[dict], cmp_cells: list[dict]) -> list[dict]:
    """
    Align cells by index and produce per-cell diff records.
    Returns a list of diffs, one entry per cell position.
    """
    max_len = max(len(base_cells), len(cmp_cells))
    diffs = []
    for i in range(max_len):
        base = base_cells[i] if i < len(base_cells) else None
        cmp  = cmp_cells[i]  if i < len(cmp_cells)  else None

        base_src = base["source"] if base else ""
        cmp_src  = cmp["source"]  if cmp  else ""
        cell_type = (cmp or base)["type"]

        if base_src == cmp_src:
            status = "unchanged"
        elif base is None:
            status = "added"
        elif cmp is None:
            status = "removed"
        else:
            status = "changed"

        diffs.append({
            "index": i,
            "type": cell_type,
            "status": status,
            "base_src": base_src,
            "cmp_src": cmp_src,
        })
    return diffs


# ── HTML rendering ────────────────────────────────────────────────────────────

PYGMENTS_CSS = HtmlFormatter(style="friendly").get_style_defs(".highlight")

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Notebook Diff Report</title>
<style>
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ font-family: 'Segoe UI', system-ui, sans-serif; background: #f5f5f5; color: #222; }}
header {{ background: #1a1a2e; color: #eee; padding: 18px 32px;
          display:flex; align-items:center; gap:20px; flex-wrap:wrap; }}
header .hdr-text {{ flex:1; min-width:0; }}
header h1 {{ font-size: 1.3rem; font-weight: 600; }}
header .meta {{ font-size: 0.82rem; opacity: 0.7; margin-top: 4px; }}
.export-all-btn {{ padding:8px 18px; border-radius:6px; cursor:pointer; font-size:0.82rem;
                   background:#2d6a4f; color:#fff; border:none; font-weight:600;
                   white-space:nowrap; }}
.export-all-btn:hover {{ background:#1b4332; }}
.tabs {{ display: flex; gap: 4px; padding: 12px 32px 0; background: #1a1a2e; flex-wrap: wrap; }}
.tab {{ padding: 8px 18px; border-radius: 6px 6px 0 0; cursor: pointer;
        font-size: 0.85rem; background: #2d2d54; color: #ccc; border: none; }}
.tab.active {{ background: #f5f5f5; color: #1a1a2e; font-weight: 600; }}
.panel {{ display: none; padding: 24px 32px; }}
.panel.active {{ display: block; }}
/* ── sub-tabs ── */
.subtab-bar {{ display: flex; align-items: center; gap: 6px; margin-bottom: 20px;
               border-bottom: 2px solid #dde; padding-bottom: 0; }}
.subtab {{ padding: 7px 18px; border-radius: 6px 6px 0 0; cursor: pointer;
           font-size: 0.83rem; background: #e8eaf6; color: #555;
           border: 1px solid #dde; border-bottom: none; margin-bottom: -2px; }}
.subtab.active {{ background: #fff; color: #1a1a2e; font-weight: 600;
                  border-color: #dde; border-bottom-color: #fff; }}
.collapse-btn {{ margin-left: auto; padding: 5px 14px; font-size: 0.78rem;
                 background: #fff; border: 1px solid #ccc; border-radius: 5px;
                 cursor: pointer; color: #444; }}
.collapse-btn:hover {{ background: #f0f0f0; }}
.export-tab-btn {{ padding: 5px 13px; font-size: 0.78rem; background: #2d6a4f;
                   border: none; border-radius: 5px; cursor: pointer; color: #fff;
                   font-weight: 600; }}
.export-tab-btn:hover {{ background: #1b4332; }}
.subpanel {{ display: none; }}
.subpanel.active {{ display: block; }}
/* ── summary badges ── */
.summary {{ display: flex; gap: 12px; margin-bottom: 20px; flex-wrap: wrap; }}
.badge {{ padding: 4px 12px; border-radius: 20px; font-size: 0.8rem; font-weight: 600; }}
.badge.changed  {{ background: #fff3cd; color: #856404; }}
.badge.added    {{ background: #d4edda; color: #155724; }}
.badge.removed  {{ background: #f8d7da; color: #721c24; }}
.badge.unchanged{{ background: #e2e3e5; color: #383d41; }}
.badge.missing  {{ background: #f8d7da; color: #721c24; }}
/* ── diff blocks ── */
.cell-block {{ background: #fff; border-radius: 8px; margin-bottom: 14px;
               border: 1px solid #ddd; overflow: hidden; }}
.cell-header {{ display: flex; align-items: center; gap: 10px; padding: 8px 14px;
                font-size: 0.78rem; font-weight: 600; cursor: pointer;
                user-select: none; border-bottom: 1px solid #eee; }}
.cell-header.changed  {{ background: #fff9e6; }}
.cell-header.added    {{ background: #eaf7ec; }}
.cell-header.removed  {{ background: #fdecea; }}
.cell-header.missing  {{ background: #fdecea; }}
.cell-header.unchanged{{ background: #f8f9fa; color: #888; }}
.cell-type-badge {{ padding: 2px 7px; border-radius: 4px; font-size: 0.72rem;
                    background: #dee2e6; color: #555; text-transform: uppercase; }}
.toggle-hint {{ margin-left: auto; font-weight: 400; opacity: 0.5; font-size: 0.75rem; }}
.cell-body {{ display: none; }}
.cell-body.expanded {{ display: block; }}
.diff-table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; }}
.diff-table th {{ padding: 6px 12px; background: #eef; font-size: 0.78rem;
                  font-weight: 600; text-align: left; border-bottom: 1px solid #ddd; }}
.diff-table th:first-child {{ border-right: 1px solid #ddd; width: 50%; }}
.diff-table td {{ vertical-align: top; padding: 0; width: 50%; }}
.diff-table td:first-child {{ border-right: 1px solid #ddd; }}
.diff-table td pre {{ margin: 0; padding: 10px 12px; white-space: pre-wrap;
                      word-break: break-all; line-height: 1.55; }}
.line-add  {{ background: #e6ffed; }}
.line-del  {{ background: #ffebe9; }}
.line-add .lnum {{ color: #22863a; }}
.line-del .lnum {{ color: #cb2431; }}
.lnum {{ display: inline-block; width: 2.5em; text-align: right; opacity: 0.45;
         margin-right: 10px; font-size: 0.75em; user-select: none; }}
{pygments_css}
</style>
</head>
<body>
<header>
  <div class="hdr-text">
    <h1>Notebook Diff Report</h1>
    <div class="meta">Base: {base_label}</div>
  </div>
  <button class="export-all-btn" onclick="downloadAll()">⬇ Export All (TXT)</button>
</header>
<div class="tabs">{tab_buttons}</div>
{panels}
<script>
// ── navigation ────────────────────────────────────────────────────────────
function showTab(idx) {{
  document.querySelectorAll('.tab').forEach((t,i)=>t.classList.toggle('active',i===idx));
  document.querySelectorAll('.panel').forEach((p,i)=>p.classList.toggle('active',i===idx));
}}
function showSubtab(btn, idx) {{
  const panel = btn.closest('.panel');
  panel.querySelectorAll('.subtab').forEach((t,i)=>t.classList.toggle('active',i===idx));
  panel.querySelectorAll('.subpanel').forEach((p,i)=>p.classList.toggle('active',i===idx));
  const cb = panel.querySelector('.collapse-btn');
  if (cb) {{
    const active = panel.querySelector('.subpanel.active');
    const anyExp = active && active.querySelector('.cell-body.expanded');
    cb.textContent = anyExp ? 'Collapse All' : 'Expand All';
  }}
}}
function collapseAll(btn) {{
  const panel = btn.closest('.panel');
  const active = panel.querySelector('.subpanel.active');
  const bodies = (active || panel).querySelectorAll('.cell-body');
  const anyExp = Array.from(bodies).some(b => b.classList.contains('expanded'));
  bodies.forEach(b => {{
    b.classList.toggle('expanded', !anyExp);
    const hint = b.previousElementSibling && b.previousElementSibling.querySelector('.toggle-hint');
    if (hint) hint.textContent = !anyExp ? '▲ collapse' : '▼ expand';
  }});
  btn.textContent = anyExp ? 'Expand All' : 'Collapse All';
}}
function toggleCell(el) {{
  const body = el.nextElementSibling;
  body.classList.toggle('expanded');
  el.querySelector('.toggle-hint').textContent = body.classList.contains('expanded') ? '▲ collapse' : '▼ expand';
}}
// ── export helpers ────────────────────────────────────────────────────────
function _triggerDownload(text, filename) {{
  const blob = new Blob([text], {{type: 'text/plain;charset=utf-8'}});
  const a    = document.createElement('a');
  a.href     = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(a.href);
}}
function downloadAll() {{
  _triggerDownload(window._exportAll, 'notebook_diff_report.txt');
}}
function downloadTab(btn, title) {{
  const panelIdx = Array.from(document.querySelectorAll('.panel'))
                        .indexOf(btn.closest('.panel'));
  const key = (window._exportTabs || [])[panelIdx];
  if (!key) {{ alert('Export data not found for this tab.'); return; }}
  const safe = title.replace(/[^a-zA-Z0-9_\-]/g, '_').replace(/_+/g,'_');
  _triggerDownload(key, safe + '.txt');
}}
// ── init ──────────────────────────────────────────────────────────────────
document.querySelectorAll('.cell-header:not(.unchanged)').forEach(h => {{
  h.nextElementSibling.classList.add('expanded');
  h.querySelector('.toggle-hint').textContent = '▲ collapse';
}});
window._exportAll  = {export_all_json};
window._exportTabs = {export_tabs_json};
</script>
</body>
</html>
"""


def syntax_highlight(code: str, cell_type: str) -> str:
    if not code.strip():
        return "<pre style='padding:10px 12px;color:#aaa;font-style:italic'>empty</pre>"
    lexer = PythonLexer() if cell_type == "code" else TextLexer()
    return highlight(code, lexer, HtmlFormatter(style="friendly"))


def render_line_diff(base_src: str, cmp_src: str) -> str:
    """Render side-by-side line diff with per-line highlights."""
    base_lines = base_src.splitlines(keepends=True) if base_src else []
    cmp_lines  = cmp_src.splitlines(keepends=True)  if cmp_src  else []

    sm = difflib.SequenceMatcher(None, base_lines, cmp_lines, autojunk=False)
    left_rows = []
    right_rows = []

    def fmt_line(line, cls, lineno):
        esc = line.rstrip("\n").replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
        num = f'<span class="lnum">{lineno}</span>'
        return f'<div class="{cls}">{num}{esc}</div>'

    left_ln = right_ln = 1
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for l in base_lines[i1:i2]:
                left_rows.append(fmt_line(l, "", left_ln)); left_ln += 1
            for l in cmp_lines[j1:j2]:
                right_rows.append(fmt_line(l, "", right_ln)); right_ln += 1
        elif tag == "replace":
            for l in base_lines[i1:i2]:
                left_rows.append(fmt_line(l, "line-del", left_ln)); left_ln += 1
            for l in cmp_lines[j1:j2]:
                right_rows.append(fmt_line(l, "line-add", right_ln)); right_ln += 1
        elif tag == "delete":
            for l in base_lines[i1:i2]:
                left_rows.append(fmt_line(l, "line-del", left_ln)); left_ln += 1
        elif tag == "insert":
            for l in cmp_lines[j1:j2]:
                right_rows.append(fmt_line(l, "line-add", right_ln)); right_ln += 1

    left_html  = "".join(left_rows)  or "<span style='color:#aaa;font-style:italic'>empty</span>"
    right_html = "".join(right_rows) or "<span style='color:#aaa;font-style:italic'>empty</span>"
    return f"<pre style='margin:0;padding:10px 12px;white-space:pre-wrap;word-break:break-all;line-height:1.55'>{left_html}</pre>", \
           f"<pre style='margin:0;padding:10px 12px;white-space:pre-wrap;word-break:break-all;line-height:1.55'>{right_html}</pre>"


def render_analysis_subpanel(base_syms: dict[str, str], cmp_syms: dict[str, str],
                             verification: dict[str, dict[str, str]],
                             semantics: dict) -> str:
    """Render the third Analysis sub-tab."""
    parts = []

    # ── 1. Domain block (from AI) ──────────────────────────────────────────
    sa = semantics.get("set_analysis") if semantics else None

    if semantics:
        order_color = {"poset": "#4a6fa5", "total_order": "#2e7d32", "neither": "#b71c1c"}.get(
            semantics.get("order_type", ""), "#555")
        order_label = {"poset": "Partial Order (Poset)", "total_order": "Total Order",
                       "neither": "Not a Valid Order"}.get(semantics.get("order_type", ""), "Unknown")
        parts.append(f"""
<div style="display:flex;gap:14px;margin-bottom:18px;flex-wrap:wrap">
  <div style="flex:2;min-width:220px;background:#1a1a2e;color:#eee;border-radius:8px;padding:18px 22px">
    <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:.08em;opacity:.55;margin-bottom:6px">Domain</div>
    <div style="font-size:1.15rem;font-weight:700;margin-bottom:10px">{semantics.get('domain_title','')}</div>
    <div style="font-size:0.84rem;line-height:1.6;opacity:.85">{semantics.get('domain_meaning','')}</div>
  </div>
  <div style="flex:1;min-width:180px;display:flex;flex-direction:column;gap:12px">
    <div style="background:#fff;border:1px solid #ddd;border-radius:8px;padding:14px 16px">
      <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:.08em;color:#888;margin-bottom:4px">Order Structure</div>
      <div style="font-size:0.95rem;font-weight:700;color:{order_color}">{order_label}</div>
      <div style="font-size:0.78rem;color:#666;margin-top:4px">{semantics.get('order_note','')}</div>
    </div>
    <div style="background:#fff;border:1px solid #ddd;border-radius:8px;padding:14px 16px">
      <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:.08em;color:#888;margin-bottom:4px">Monoid Type</div>
      <div style="font-size:0.88rem;font-weight:600;color:#333">{semantics.get('monoid_type','')}</div>
    </div>
  </div>
</div>
<div style="background:#f7f9ff;border-left:4px solid #4a6fa5;border-radius:0 8px 8px 0;padding:14px 18px;margin-bottom:16px">
  <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:.08em;color:#4a6fa5;font-weight:700;margin-bottom:6px">Contribution</div>
  <div style="font-size:0.88rem;line-height:1.65;color:#333">{semantics.get('contribution','')}</div>
</div>
""")
        # ── Set & Application block ────────────────────────────────────────
        if sa:
            elems    = sa.get("elements", [])
            chain_html = " &nbsp;&#8249;&nbsp; ".join(
                f'<code style="background:#e8eaf6;padding:2px 6px;border-radius:3px;font-size:0.8rem">{e}</code>'
                for e in elems
            )
            flag     = sa.get("flag")
            flag_html = ""
            if flag:
                ftype, fmsg = flag
                fc = {"error": ("#b71c1c", "#fff5f5", "#f8d7da"), "warning": ("#7c5a00", "#fffdf0", "#fff3cd")}.get(ftype, ("#555", "#f5f5f5", "#eee"))
                flag_html = (
                    f'<div style="margin-top:14px;padding:10px 14px;background:{fc[1]};'
                    f'border:1px solid {fc[2]};border-radius:6px;font-size:0.8rem;color:{fc[0]};line-height:1.6">'
                    f'<strong>{"⛔ Structural Violation" if ftype=="error" else "⚠ Note"}:</strong> {fmsg}</div>'
                )
            parts.append(f"""
<div style="background:#fff;border:1px solid #ddd;border-radius:8px;overflow:hidden;margin-bottom:22px">
  <div style="padding:10px 16px;background:#f0f4ff;border-bottom:1px solid #dde;
              font-size:0.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#4a5fa5">
    Set &amp; Application
  </div>
  <div style="padding:16px 18px">
    <div style="margin-bottom:14px">
      <div style="font-size:0.68rem;text-transform:uppercase;letter-spacing:.06em;color:#888;font-weight:700;margin-bottom:6px">Elements Q</div>
      <div style="line-height:2">{chain_html}</div>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:14px">
      <div style="background:#f8f9fa;border-radius:6px;padding:10px 13px">
        <div style="font-size:0.68rem;text-transform:uppercase;color:#888;font-weight:700;margin-bottom:4px">Order Structure</div>
        <div style="font-size:0.82rem;color:#333">{sa.get('order','')}</div>
      </div>
      <div style="background:#f8f9fa;border-radius:6px;padding:10px 13px">
        <div style="font-size:0.68rem;text-transform:uppercase;color:#888;font-weight:700;margin-bottom:4px">Operation ⊗ &amp; Unit</div>
        <div style="font-size:0.82rem;color:#333">{sa.get('operation','')} &nbsp;|&nbsp; unit = <code>{sa.get('unit','')}</code></div>
      </div>
    </div>
    <div style="background:#f8f9fa;border-radius:6px;padding:10px 13px;margin-bottom:4px">
      <div style="font-size:0.68rem;text-transform:uppercase;color:#888;font-weight:700;margin-bottom:4px">Intended Application</div>
      <div style="font-size:0.82rem;color:#333;line-height:1.6">{sa.get('intended','')}</div>
    </div>
    {flag_html}
  </div>
</div>""")
    else:
        parts.append('<p style="color:#888;padding:8px 0 18px;font-style:italic">No API key set — semantic analysis skipped. Add ANTHROPIC_API_KEY to the config.</p>')

    # ── 2. Structural validity table ──────────────────────────────────────
    all_names = list(dict.fromkeys(list(base_syms) + list(cmp_syms)))
    if all_names:
        rows = []
        for name in all_names:
            src = cmp_syms.get(name) or base_syms.get(name, "")
            checks = check_structural_validity(name, src)
            ok_all = all(c["ok"] for c in checks)
            present_in_cmp = name in cmp_syms
            status_icon = "✓" if (ok_all and present_in_cmp) else ("⚠" if present_in_cmp else "✗")
            status_color = ("#1b5e20" if ok_all and present_in_cmp
                            else ("#e65100" if present_in_cmp else "#b71c1c"))
            bg = "#f6fff6" if ok_all and present_in_cmp else ("#fffaf4" if present_in_cmp else "#fff5f5")

            detail_rows = "".join(
                f'<tr><td style="padding:3px 10px;color:#555;font-size:0.77rem">'
                f'{"✓" if c["ok"] else "✗"} {c["label"]}</td></tr>'
                for c in checks
            )
            detail_table = (
                f'<table style="margin-top:6px;border-collapse:collapse">{detail_rows}</table>'
                if not ok_all else ""
            )
            rows.append(f"""
  <tr style="background:{bg}">
    <td style="padding:8px 14px;font-weight:600;font-size:0.82rem;border-bottom:1px solid #eee;
               vertical-align:top;white-space:nowrap">
      <code>{name}</code>
    </td>
    <td style="padding:8px 14px;font-size:1rem;color:{status_color};font-weight:700;
               border-bottom:1px solid #eee;vertical-align:top">{status_icon}</td>
    <td style="padding:8px 14px;font-size:0.8rem;color:#555;border-bottom:1px solid #eee">
      {"All criteria met" if ok_all and present_in_cmp else
       ("Not in this notebook" if not present_in_cmp else
        ", ".join(c["label"] for c in checks if not c["ok"]))}
      {detail_table}
    </td>
  </tr>""")

        parts.append(f"""
<div style="background:#fff;border:1px solid #ddd;border-radius:8px;overflow:hidden;margin-bottom:22px">
  <div style="padding:10px 16px;background:#f0f4ff;border-bottom:1px solid #dde;
              font-size:0.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#4a5fa5">
    Structural Validity
  </div>
  <table style="width:100%;border-collapse:collapse">
    <thead>
      <tr style="background:#f8f9fa">
        <th style="padding:7px 14px;text-align:left;font-size:0.75rem;color:#666;border-bottom:2px solid #eee">Class / Function</th>
        <th style="padding:7px 14px;text-align:left;font-size:0.75rem;color:#666;border-bottom:2px solid #eee">Valid</th>
        <th style="padding:7px 14px;text-align:left;font-size:0.75rem;color:#666;border-bottom:2px solid #eee">Notes</th>
      </tr>
    </thead>
    <tbody>{"".join(rows)}</tbody>
  </table>
</div>""")

    # ── 3. Order & Monoid verification code ───────────────────────────────
    ver_blocks = []
    for class_name, methods in verification.items():
        if class_name not in cmp_syms:
            continue
        for method_name, method_src in methods.items():
            esc = method_src.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
            ver_blocks.append(f"""
<div class="cell-block" style="margin-bottom:10px">
  <div class="cell-header unchanged" onclick="toggleCell(this)" style="cursor:pointer">
    <span class="cell-type-badge">verify</span>
    <code>{class_name}.{method_name}</code> — where the constraint is checked
    <span class="toggle-hint">▼ expand</span>
  </div>
  <div class="cell-body">
    <pre style="margin:0;padding:12px 16px;font-size:0.8rem;line-height:1.55;
                white-space:pre-wrap;word-break:break-all;background:#fafafa">{esc}</pre>
  </div>
</div>""")

    if ver_blocks:
        parts.append(f"""
<div style="background:#fff;border:1px solid #ddd;border-radius:8px;overflow:hidden;margin-bottom:22px">
  <div style="padding:10px 16px;background:#f0f4ff;border-bottom:1px solid #dde;
              font-size:0.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:#4a5fa5">
    Where Order &amp; Monoid Constraints Are Verified
  </div>
  <div style="padding:14px 16px">{"".join(ver_blocks)}</div>
</div>""")

    return "".join(parts) if parts else "<p>No analysis available.</p>"


def _title_block(title, url, side):
    link = f'<a href="{url}" target="_blank" style="font-size:0.75rem;opacity:0.55;word-break:break-all">{url}</a>' if url else ""
    return (
        f'<div style="flex:1;min-width:0;padding:12px 16px;background:#f0f4ff;'
        f'border-radius:6px;border:1px solid #d0d8f0">'
        f'<div style="font-size:0.7rem;text-transform:uppercase;letter-spacing:.06em;'
        f'color:#6672aa;font-weight:700;margin-bottom:4px">{side}</div>'
        f'<div style="font-size:1rem;font-weight:700;color:#1a1a2e;margin-bottom:4px">{title}</div>'
        f'{link}</div>'
    )


def _cell_block(header_class: str, header_label: str, type_badge: str,
                left_pre: str, right_pre: str, base_col: str, cmp_col: str) -> str:
    return f"""
<div class="cell-block">
  <div class="cell-header {header_class}" onclick="toggleCell(this)">
    <span class="cell-type-badge">{type_badge}</span>
    {header_label}
    <span class="toggle-hint">▼ expand</span>
  </div>
  <div class="cell-body">
    <table class="diff-table">
      <tr><th>{base_col}</th><th>{cmp_col}</th></tr>
      <tr><td>{left_pre}</td><td>{right_pre}</td></tr>
    </table>
  </div>
</div>"""


def render_cell_subpanel(diffs: list[dict], base_col: str, cmp_col: str) -> str:
    counts = {"changed": 0, "added": 0, "removed": 0, "unchanged": 0}
    for d in diffs:
        counts[d["status"]] += 1

    summary = "".join(
        f'<span class="badge {k}">{v} {k}</span>'
        for k, v in counts.items() if v
    )

    label_map = {"changed": "Changed", "added": "Added", "removed": "Removed", "unchanged": "Unchanged"}
    blocks = []
    for d in diffs:
        st = d["status"]
        if st == "unchanged":
            left_pre = syntax_highlight(d["base_src"], d["type"])
            right_pre = syntax_highlight(d["cmp_src"], d["type"])
        else:
            left_pre, right_pre = render_line_diff(d["base_src"], d["cmp_src"])
        blocks.append(_cell_block(
            st, f"Cell {d['index'] + 1} — <em>{label_map[st]}</em>",
            d["type"], left_pre, right_pre, base_col, cmp_col,
        ))

    return f'<div class="summary">{summary}</div>' + "".join(blocks)


def render_symbol_subpanel(base_syms: dict[str, str], cmp_syms: dict[str, str],
                           base_col: str, cmp_col: str) -> str:
    seen = set()
    ordered = []
    for n in list(base_syms.keys()) + list(cmp_syms.keys()):
        if n not in seen:
            seen.add(n)
            ordered.append(n)

    if not ordered:
        return '<p style="color:#888;padding:20px">No classes or target functions found in either notebook.</p>'

    counts = {"changed": 0, "added": 0, "missing": 0, "unchanged": 0}
    blocks = []
    for name in ordered:
        base_src = base_syms.get(name, "")
        cmp_src  = cmp_syms.get(name, "")

        if base_src and cmp_src and base_src == cmp_src:
            st, label = "unchanged", "Unchanged"
            left_pre = syntax_highlight(base_src, "code")
            right_pre = syntax_highlight(cmp_src, "code")
        elif base_src and cmp_src:
            st, label = "changed", "Changed"
            left_pre, right_pre = render_line_diff(base_src, cmp_src)
        elif base_src:
            st, label = "missing", "Missing in comparison"
            left_pre = syntax_highlight(base_src, "code")
            right_pre = "<pre style='padding:10px 12px;color:#aaa;font-style:italic'>not present</pre>"
        else:
            st, label = "added", "Only in comparison"
            left_pre = "<pre style='padding:10px 12px;color:#aaa;font-style:italic'>not present</pre>"
            right_pre = syntax_highlight(cmp_src, "code")

        counts[st] = counts.get(st, 0) + 1
        kind = "class" if (base_src or cmp_src).lstrip().startswith("class") else "def"
        blocks.append(_cell_block(st, f"<code>{name}</code> — <em>{label}</em>", kind,
                                  left_pre, right_pre, base_col, cmp_col))

    summary = "".join(
        f'<span class="badge {k}">{v} {k}</span>'
        for k, v in counts.items() if v
    )
    return f'<div class="summary">{summary}</div>' + "".join(blocks)


def render_panel(diffs: list[dict], base_syms: dict[str, str], cmp_syms: dict[str, str],
                 base_label: str, cmp_label: str,
                 base_title: str = "", cmp_title: str = "",
                 base_url: str = "", cmp_url: str = "",
                 verification: dict | None = None,
                 semantics: dict | None = None) -> str:
    b_title = base_title or base_label
    c_title = cmp_title or cmp_label

    notebook_header = (
        f'<div style="display:flex;gap:12px;margin-bottom:20px;flex-wrap:wrap">'
        f'{_title_block(b_title, base_url, "Base")}'
        f'{_title_block(c_title, cmp_url, "Comparing")}'
        f'</div>'
    )

    cell_subpanel     = render_cell_subpanel(diffs, b_title, c_title)
    symbol_subpanel   = render_symbol_subpanel(base_syms, cmp_syms, b_title, c_title)
    analysis_subpanel = render_analysis_subpanel(
        base_syms, cmp_syms,
        verification or {},
        semantics or {},
    )

    safe_title = (c_title or "notebook").replace('"', '&quot;')
    subtab_bar = (
        '<div class="subtab-bar">'
        '<button class="subtab active" onclick="showSubtab(this,0)">Cell by Cell</button>'
        '<button class="subtab" onclick="showSubtab(this,1)">Classes &amp; Functions</button>'
        '<button class="subtab" onclick="showSubtab(this,2)">Analysis</button>'
        f'<button class="collapse-btn" onclick="collapseAll(this)">Collapse All</button>'
        f'<button class="export-tab-btn" onclick="downloadTab(this,\'{safe_title}\')">⬇ Export Tab</button>'
        '</div>'
    )

    return (
        notebook_header
        + subtab_bar
        + f'<div class="subpanel active">{cell_subpanel}</div>'
        + f'<div class="subpanel">{symbol_subpanel}</div>'
        + f'<div class="subpanel">{analysis_subpanel}</div>'
    )


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    if not BASE_NOTEBOOK:
        sys.exit("Set BASE_NOTEBOOK in the CONFIG section of this file.")
    if not COMPARE_NOTEBOOKS:
        sys.exit("Add at least one entry to COMPARE_NOTEBOOKS.")

    print(f"Loading base notebook: {BASE_NOTEBOOK}")
    base_nb, base_drive_name = load_notebook(BASE_NOTEBOOK)
    base_cells = cells_from_notebook(base_nb)
    base_label = notebook_label(BASE_NOTEBOOK)
    base_title = notebook_title(base_nb, BASE_NOTEBOOK, base_drive_name)
    base_syms  = extract_symbols(base_cells)
    print(f"  Name: {base_title}")
    print(f"  Symbols found: {list(base_syms.keys()) or 'none'}")

    tab_buttons = []
    panels = []
    panels_data = []

    loaded = 0
    for idx, cmp_source in enumerate(COMPARE_NOTEBOOKS):
        print(f"Loading comparison notebook [{idx+1}/{len(COMPARE_NOTEBOOKS)}]: {cmp_source}")
        try:
            cmp_nb, cmp_drive_name = load_notebook(cmp_source)
        except Exception as e:
            print(f"  SKIPPED — {e}")
            cmp_label = notebook_label(cmp_source)
            active = "active" if loaded == 0 else ""
            tab_buttons.append(f'<button class="tab {active} error" onclick="showTab({loaded})">{cmp_label}</button>')
            panels.append(
                f'<div class="panel {active}">'
                f'<div style="padding:24px;color:#721c24;background:#f8d7da;border-radius:8px">'
                f'<strong>Could not load notebook:</strong><br><code>{cmp_source}</code><br><br>{e}'
                f'</div></div>'
            )
            panels_data.append({
                "cmp_title": cmp_label,
                "base_title": base_title or base_label,
                "cmp_url": cmp_source,
                "error": str(e),
                "diffs": [],
                "base_syms": {},
                "cmp_syms": {},
                "semantics": {},
                "verification": {},
            })
            loaded += 1
            continue

        cmp_cells = cells_from_notebook(cmp_nb)
        cmp_label = notebook_label(cmp_source)
        cmp_title = notebook_title(cmp_nb, cmp_source, cmp_drive_name)
        cmp_syms  = extract_symbols(cmp_cells)
        print(f"  Name: {cmp_title}")
        print(f"  Symbols found: {list(cmp_syms.keys()) or 'none'}")

        print(f"  Running analysis...")
        verification = find_verification_methods(cmp_syms)
        semantics    = analyze_semantics(cmp_title, base_syms, cmp_syms, ANTHROPIC_API_KEY)
        if semantics:
            print(f"  Domain: {semantics.get('domain_title')} | Order: {semantics.get('order_type')}")
        else:
            print(f"  Semantic analysis skipped (no API key).")

        diffs = compute_cell_diffs(base_cells, cmp_cells)
        panel_html = render_panel(
            diffs, base_syms, cmp_syms,
            base_label, cmp_label,
            base_title=base_title, cmp_title=cmp_title,
            base_url=BASE_NOTEBOOK, cmp_url=cmp_source,
            verification=verification,
            semantics=semantics,
        )

        panels_data.append({
            "cmp_title": cmp_title or cmp_label,
            "base_title": base_title or base_label,
            "cmp_url": cmp_source,
            "diffs": diffs,
            "base_syms": base_syms,
            "cmp_syms": cmp_syms,
            "semantics": semantics,
            "verification": verification,
        })

        active = "active" if loaded == 0 else ""
        tab_buttons.append(f'<button class="tab {active}" onclick="showTab({loaded})">{cmp_title or cmp_label}</button>')
        panels.append(f'<div class="panel {active}">{panel_html}</div>')
        loaded += 1

    export_all_text  = build_text_export(base_title or base_label, panels_data)
    export_tabs_text = [build_text_export(base_title or base_label, [pd]) for pd in panels_data]

    html = HTML_TEMPLATE.format(
        pygments_css=PYGMENTS_CSS,
        base_label=base_title or base_label,
        tab_buttons="".join(tab_buttons),
        panels="".join(panels),
        export_all_json=json.dumps(export_all_text),
        export_tabs_json=json.dumps(export_tabs_text),
    )

    out = pathlib.Path(OUTPUT_FILE)
    out.write_text(html, encoding="utf-8")
    print(f"\nReport written to: {out.resolve()}")
    print("Open it in your browser to view the diff.")


if __name__ == "__main__":
    main()
