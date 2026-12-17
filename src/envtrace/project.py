"""Analyse a project: its own env reads plus the SDK variables it still needs."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import EnvRead
from .scanner import scan_source
from .usage import Need, Notice, detect

SKIP_DIRS = {
    ".git",
    ".hg",
    ".venv",
    "venv",
    "env",
    ".env",
    "node_modules",
    "__pycache__",
    "build",
    "dist",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "site-packages",
    ".eggs",
}
TEST_DIRS = {"tests", "test", "testing"}
# Variables set by the OS, shells, CI or tooling: never part of an app's .env.
SYSTEM_NAMES = {
    "PATH",
    "HOME",
    "USER",
    "USERNAME",
    "LOGNAME",
    "SHELL",
    "TERM",
    "PWD",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "TZ",
    "EDITOR",
    "PAGER",
    "DISPLAY",
    "HOSTNAME",
    "CI",
    "NO_COLOR",
    "FORCE_COLOR",
    "COLUMNS",
    "LINES",
    "VIRTUAL_ENV",
    "DJANGO_SETTINGS_MODULE",
    "PYTEST_CURRENT_TEST",
}
SYSTEM_PREFIXES = ("PYTHON", "PIP_", "LC_", "XDG_", "GITHUB_", "RUNNER_", "CONDA_", "UV_")


# Reads that happen when settings load, whatever function or class they sit in.
UNCONDITIONAL_HOW = {"pydantic", "django-environ", "env-lib", "decouple", "listed"}


def is_system(name: str) -> bool:
    return name in SYSTEM_NAMES or name.startswith(SYSTEM_PREFIXES)


CONFIG_GLOBS = ("*.yml", "*.yaml", "*.toml", "*.ini", "*.cfg", "*.conf")
CONFIG_SKIP = {".github", ".gitlab", ".circleci", "helm", "charts", "k8s", "kubernetes"}
CONFIG_SKIP_FILES = {
    "pyproject.toml",
    "poetry.lock",
    "uv.lock",
    "pnpm-lock.yaml",
    ".pre-commit-config.yaml",
    "mkdocs.yml",
    "codecov.yml",
    ".readthedocs.yaml",
    "dependabot.yml",
}
# ${VAR}, ${VAR:-default}, ${VAR-default}, ${VAR:default}, ${VAR:?error}
PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?:(:?\?)[^}]*|(:?-|:)[^}]*)?\}")


def scan_config_files(root: Path):
    """Yield (name, required, location) for ${VAR} placeholders in compose and config files."""
    if not root.is_dir():
        return
    seen: set[Path] = set()
    for pattern in CONFIG_GLOBS:
        for p in sorted(root.rglob(pattern)):
            parts = set(p.relative_to(root).parts[:-1])
            if (
                p in seen
                or parts & (SKIP_DIRS | TEST_DIRS | CONFIG_SKIP)
                or p.name in CONFIG_SKIP_FILES
            ):
                continue
            seen.add(p)
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            rel = str(p.relative_to(root))
            for i, line in enumerate(lines, 1):
                if line.lstrip().startswith("#"):
                    continue
                for m in PLACEHOLDER.finditer(line):
                    has_default = m.group(3) is not None
                    yield m.group(1), not has_default, f"{rel}:{i}"


@dataclass
class Variable:
    name: str
    required: bool
    source: str  # "code" or an integration label
    locations: list[str] = field(default_factory=list)
    note: str = ""
    alternatives: list[str] = field(default_factory=list)
    docs: str = ""
    is_pattern: bool = False
    # True when every required read sits inside an if/match/except branch, so the variable is
    # needed only on that code path (e.g. one of several selectable providers).
    conditional: bool = True


@dataclass
class Report:
    variables: dict[str, Variable]
    notices: list[Notice]
    files_scanned: int

    def required(self, strict: bool = False) -> list[Variable]:
        return [
            v
            for v in self.variables.values()
            if v.required and not v.is_pattern and (strict or not v.conditional)
        ]


def iter_python_files(root: Path, include_tests: bool = False):
    if root.is_file():
        yield root
        return
    for p in sorted(root.rglob("*.py")):
        parts = set(p.relative_to(root).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        if not include_tests and (
            parts & TEST_DIRS
            or p.name.startswith("test_")
            or p.name.endswith("_test.py")
            or p.name == "conftest.py"
        ):
            continue
        yield p


def analyze(root: Path | str, include_tests: bool = False) -> Report:
    root = Path(root)
    own: list[EnvRead] = []
    needs: list[Need] = []
    notices: list[Notice] = []
    count = 0
    for p in iter_python_files(root, include_tests):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        count += 1
        rel = str(p.relative_to(root)) if root.is_dir() else p.name
        own.extend(scan_source(text, rel, candidates=False))
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        n, notes = detect(tree, rel)
        needs.extend(n)
        notices.extend(notes)

    variables: dict[str, Variable] = {}
    for name, required, loc in scan_config_files(root):
        if is_system(name):
            continue
        v = variables.setdefault(name, Variable(name, False, "code"))
        v.required = v.required or required
        if required:
            v.conditional = False  # config files are read on every start
        if loc not in v.locations:
            v.locations.append(loc)
    for r in own:
        if is_system(r.name):
            continue
        v = variables.setdefault(r.name, Variable(r.name, False, "code", is_pattern=r.is_pattern))
        v.required = v.required or r.required
        if r.required and (not r.branch or r.how in UNCONDITIONAL_HOW):
            v.conditional = False
        loc = f"{r.file}:{r.line}"
        if loc not in v.locations:
            v.locations.append(loc)
    for n in needs:
        v = variables.get(n.name)
        if v is None:
            v = variables[n.name] = Variable(
                n.name,
                n.required,
                n.integration,
                note=n.note,
                alternatives=n.alternatives,
                docs=n.docs,
            )
        elif v.source != "code":
            v.required = v.required or n.required
        if n.required and not n.conditional:
            v.conditional = False
        loc = f"{n.file}:{n.line}"
        if loc not in v.locations:
            v.locations.append(loc)
    return Report(variables, notices, count)


# --- .env file keys (names only, values are never kept) ----------------------------------

KEY_LINE = re.compile(r"^\s*#?\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def keys_in_env_file(path: Path) -> set[str]:
    """Variable names defined (or present but commented out) in an env file."""
    keys: set[str] = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = KEY_LINE.match(line)
        if m:
            keys.add(m.group(1))
    return keys


# --- template ------------------------------------------------------------------------------

HEADER = (
    "# Generated by envtrace. Fill in your own values; this file holds no secrets.\n"
    "# Optional variables are commented out: an empty value would replace the code's default.\n"
)


def _where(locations: list[str]) -> str:
    return ", ".join(locations[:3]) + (" …" if len(locations) > 3 else "")


def _entry(v: Variable, active: bool, show_location: bool = True) -> list[str]:
    lines = []
    if show_location:
        lines.append(f"# {_where(v.locations)}")
    if v.note:
        lines.append(f"# {v.note}")
    if v.alternatives:
        lines.append(f"# alternatively: {', '.join(v.alternatives)}")
    prefix = "" if active and not v.is_pattern else "# "
    lines.append(f"{prefix}{v.name}=")
    return lines


def render(report: Report, only: set[str] | None = None) -> str:
    vs = [v for v in report.variables.values() if only is None or v.name in only]
    sections: list[tuple[str, list[Variable], bool]] = []
    code = [v for v in vs if v.source == "code"]
    sections.append(
        (
            "Required by your code and config files",
            sorted((v for v in code if v.required), key=lambda v: v.name),
            True,
        )
    )
    sections.append(
        (
            "Optional in your code and config files (they have a default)",
            sorted((v for v in code if not v.required), key=lambda v: v.name),
            True,
        )
    )
    labels = sorted({v.source for v in vs if v.source != "code"})
    for label in labels:
        group = [v for v in vs if v.source == label]
        group.sort(key=lambda v: (not v.required, v.name))
        used = sorted({loc for v in group for loc in v.locations})
        sections.append((f"{label}, read by the SDK itself (used at {_where(used)})", group, False))
    out = [HEADER]
    for title, group, per_var_location in sections:
        if not group:
            continue
        out.append(f"# --- {title} ---")
        docs = next((v.docs for v in group if v.docs), "")
        if docs:
            out.append(f"# docs: {docs}")
        for v in group:
            out.extend(_entry(v, v.required, per_var_location))
        out.append("")
    for n in report.notices:
        out.append(f"# NOTE {n.integration} at {n.file}:{n.line}: {n.message}")
    return "\n".join(out).rstrip() + "\n"
