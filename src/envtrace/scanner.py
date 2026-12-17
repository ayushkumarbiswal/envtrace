"""Find environment-variable reads in Python source.

A cheap regex pre-filter skips files that cannot contain a read; files that pass are parsed
with ``ast`` so that aliases, constants, defaults and multi-line calls are handled correctly.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .configlibs import _env_objects, config_library_reads
from .models import EnvRead

# Files without any of these tokens are skipped before parsing.
PREFILTER = re.compile(
    r"environ|getenv|_env\b|env\(|_secret\b|secret_|from_env|get_secret|BaseSettings|decouple",
    re.IGNORECASE,
)

# Shape of a conventional environment variable name.
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")

# Helper functions that libraries use to read env vars on your behalf
# (e.g. LangChain's secret_from_env / from_env, LiteLLM's get_secret).
HELPER_NAME = re.compile(r"(^|_)(env|secret)(_|$)|from_env|get_secret", re.IGNORECASE)

CASTS = {"int": "int", "float": "float", "bool": "bool"}
# Keyword arguments whose value is an env var *name*: api_key_env="ANTHROPIC_API_KEY".
ENV_NAME_KWARG = re.compile(r"(^|_)env(_var|_name|_key)?$|^env_?var|^env_?name", re.IGNORECASE)
# Collections of env var names: REQUIRED_ENV_VARS = ["OPENAI_API_KEY", ...]
ENV_LIST_TARGET = re.compile(r"ENV|VARS|KEYS|SECRETS|REQUIRED", re.IGNORECASE)
SECRETISH = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|DSN|CREDENTIAL")
TRUTHY = {"true", "1", "yes", "on"}


class _Aliases:
    """Names under which ``os``, ``os.environ`` and ``os.getenv`` are reachable in a module."""

    def __init__(self) -> None:
        self.os: set[str] = set()
        self.environ: set[str] = set()
        self.getenv: set[str] = set()

    def collect(self, tree: ast.AST) -> None:
        self.environ_attrs: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "os":
                        self.os.add(a.asname or "os")
            elif isinstance(node, ast.ImportFrom) and node.module == "os":
                for a in node.names:
                    if a.name == "environ":
                        self.environ.add(a.asname or "environ")
                    elif a.name == "getenv":
                        self.getenv.add(a.asname or "getenv")
        # Second pass: `env = env or os.environ`, `self._environ = os.environ`.
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            value = node.value
            values = value.values if isinstance(value, ast.BoolOp) else [value]
            if not any(self.is_environ(v) for v in values):
                continue
            for t in node.targets:
                if isinstance(t, ast.Name):
                    self.environ.add(t.id)
                elif isinstance(t, ast.Attribute):
                    self.environ_attrs.add(t.attr)

    def _is_os(self, node: ast.AST) -> bool:
        # `os`, an alias of it, or `os` reached through another module (`_client.os`, `sdk._os`),
        # which SDKs use so tests can patch the environment.
        if isinstance(node, ast.Name):
            return node.id in self.os or node.id in {"os", "_os"}
        return isinstance(node, ast.Attribute) and node.attr in {"os", "_os"}

    def is_environ(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.environ
        if isinstance(node, ast.Attribute) and node.attr in getattr(self, "environ_attrs", ()):
            return True  # self._environ = os.environ
        return (
            isinstance(node, ast.Attribute) and node.attr == "environ" and self._is_os(node.value)
        )

    def is_getenv(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.getenv
        return isinstance(node, ast.Attribute) and node.attr == "getenv" and self._is_os(node.value)


def string_constants(tree: ast.AST) -> dict[str, str]:
    """Public alias used when building a package-wide constant table."""
    return _string_constants(tree)


def _string_constants(tree: ast.AST) -> dict[str, str]:
    """Module- and class-level ``NAME = "VALUE"`` assignments, for resolving ``getenv(NAME)``."""
    consts: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        consts[t.id] = node.value.value
                    elif isinstance(t, ast.Attribute):
                        consts[t.attr] = node.value.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and isinstance(node.target, ast.Name)
        ):
            consts[node.target.id] = node.value.value
    return consts


def _resolve_name(node: ast.AST, consts: dict[str, str]) -> tuple[str | None, bool]:
    """Return (name or pattern, is_pattern). ``None`` means the name is fully dynamic."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, False
    if isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id], False
    if isinstance(node, ast.Attribute) and node.attr in consts:
        return consts[node.attr], False
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            else:
                parts.append("*")
        pattern = "".join(parts)
        return (pattern, True) if pattern.strip("*") else (None, False)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, lp = _resolve_name(node.left, consts)
        right, rp = _resolve_name(node.right, consts)
        if left is None and right is None:
            return None, False
        return f"{left or '*'}{right or '*'}", lp or rp or left is None or right is None
    return None, False


def _call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str, aliases: _Aliases, consts: dict[str, str]) -> None:
        self.path = path
        self.aliases = aliases
        self.consts = consts
        self.scope: list[str] = []
        self.parents: dict[ast.AST, ast.AST] = {}
        self.reads: list[EnvRead] = []
        self.has_dynamic = False
        self.config_names: set[str] = set()
        self.named = True

    # --- scope tracking -------------------------------------------------
    def _scoped(self, node: ast.AST, name: str) -> None:
        self.scope.append(name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scoped(node, node.name)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    # --- helpers ----------------------------------------------------------
    def _cast_of(self, node: ast.AST) -> str | None:
        parent = self.parents.get(node)
        if isinstance(parent, ast.Call) and node in parent.args:
            return CASTS.get(_call_name(parent.func))
        # getenv("X", "").lower() == "true"
        while isinstance(parent, (ast.Attribute, ast.Call)):
            node, parent = parent, self.parents.get(parent)
        if isinstance(parent, ast.Compare):
            for c in parent.comparators:
                if isinstance(c, ast.Constant) and str(c.value).lower() in TRUTHY:
                    return "bool"
        return None

    def _in_branch(self, node: ast.AST) -> bool:
        child, parent = node, self.parents.get(node)
        while parent is not None:
            if (
                isinstance(parent, ast.If)
                and child is not parent.test
                and "__name__" not in ast.unparse(parent.test)  # main guards always run
            ):
                return True
            if isinstance(parent, (ast.Match, ast.ExceptHandler)):
                return True
            if isinstance(parent, ast.IfExp) and child is not parent.test:
                return True
            child, parent = parent, self.parents.get(parent)
        return False

    def _add(self, key: ast.AST, node: ast.AST, how: str, has_default: bool) -> None:
        name, is_pattern = _resolve_name(key, self.consts)
        if name is None:
            self.has_dynamic = True
            name = "<dynamic>"
        self.reads.append(
            EnvRead(
                name=name,
                file=self.path,
                line=getattr(node, "lineno", 0),
                scope=".".join(self.scope) or "<module>",
                how=how,
                has_default=has_default,
                cast=self._cast_of(node),
                is_pattern=is_pattern,
                dynamic=name == "<dynamic>",
                branch=self._in_branch(node),
            )
        )

    # --- reads ------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        default_kw = any(k.arg == "default" for k in node.keywords)
        if self.aliases.is_getenv(f) and node.args:
            self._add(node.args[0], node, "getenv", len(node.args) > 1 or default_kw)
        elif (
            isinstance(f, ast.Attribute)
            and f.attr in {"get", "setdefault", "pop"}
            and self.aliases.is_environ(f.value)
            and node.args
        ):
            how = "environ.get" if f.attr != "setdefault" else "setdefault"
            self._add(node.args[0], node, how, len(node.args) > 1 or default_kw)
        elif self._is_config_lib_call(f):
            pass  # handled by configlibs
        elif HELPER_NAME.search(_call_name(f)):
            # Library helpers: take every upper-case constant argument that looks like an env name.
            args = list(node.args) + [k.value for k in node.keywords]
            for a in args:
                # secret_from_env(["AZURE_OPENAI_API_KEY", "OPENAI_API_KEY"]) passes a list.
                elems = a.elts if isinstance(a, (ast.List, ast.Tuple)) else [a]
                for e in elems:
                    if (
                        isinstance(e, ast.Constant)
                        and isinstance(e.value, str)
                        and ENV_NAME.match(e.value)
                    ):
                        self._add(e, node, "helper", default_kw)
        if self.named:
            for k in node.keywords:
                if (
                    k.arg
                    and ENV_NAME_KWARG.search(k.arg)
                    and isinstance(k.value, ast.Constant)
                    and isinstance(k.value.value, str)
                    and ENV_NAME.match(k.value.value)
                ):
                    self._add(k.value, node, "named", not SECRETISH.search(k.value.value))
        self.generic_visit(node)

    def _is_config_lib_call(self, f: ast.AST) -> bool:
        if isinstance(f, ast.Name):
            return f.id in self.config_names
        return (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id in self.config_names
        ) or _call_name(f) == "Env"

    def visit_Assign(self, node: ast.Assign) -> None:
        if self.named and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
            target = " ".join(ast.unparse(t) for t in node.targets)
            if ENV_LIST_TARGET.search(target):
                optional = "OPTIONAL" in target.upper()
                for e in node.value.elts:
                    if (
                        isinstance(e, ast.Constant)
                        and isinstance(e.value, str)
                        and ENV_NAME.match(e.value)
                    ):
                        has_default = optional or not SECRETISH.search(e.value)
                        self._add(e, e, "listed", has_default)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if isinstance(node.ctx, ast.Load) and self.aliases.is_environ(node.value):
            self._add(node.slice, node, "environ[]", False)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        for op, comp in zip(node.ops, node.comparators):
            if isinstance(op, (ast.In, ast.NotIn)) and self.aliases.is_environ(comp):
                self._add(node.left, node, "in", True)
        self.generic_visit(node)


def scan_source(
    source: str,
    path: str = "<string>",
    *,
    candidates: bool = True,
    extra_consts: dict[str, str] | None = None,
    named: bool = True,
) -> list[EnvRead]:
    """Return every environment-variable read found in ``source``.

    When the module also reads env vars through names it cannot resolve, and ``candidates`` is
    true, upper-case string constants shaped like env names are returned as low-confidence
    ``candidate`` reads (this is how libraries such as botocore keep their variable names).
    """
    if not PREFILTER.search(source):
        return []
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    aliases = _Aliases()
    aliases.collect(tree)
    consts = dict(extra_consts or {})
    consts.update(_string_constants(tree))
    visitor = _Visitor(path, aliases, consts)
    env_objs, decouple = _env_objects(tree)
    visitor.config_names = env_objs | decouple
    visitor.named = named
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            visitor.parents[child] = parent
    visitor.visit(tree)
    reads = [r for r in visitor.reads if not r.dynamic] + config_library_reads(tree, path)
    if candidates and visitor.has_dynamic:
        seen = {r.name for r in reads}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and ENV_NAME.match(node.value)
                and node.value not in seen
            ):
                seen.add(node.value)
                reads.append(EnvRead(node.value, path, node.lineno, "<module>", "candidate", True))
    return reads


def scan_file(path: Path | str, **kw) -> list[EnvRead]:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return scan_source(text, str(p), **kw)
