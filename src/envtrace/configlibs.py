"""Environment reads made through common configuration libraries.

Covers pydantic-settings (``BaseSettings``), django-environ (``environ.Env``), environs
(``Env``) and python-decouple (``config``). Each returns ordinary :class:`EnvRead` records.
"""

from __future__ import annotations

import ast

from .models import EnvRead

# Typed reader methods shared by django-environ and environs.
ENV_METHODS = {
    "str",
    "bool",
    "int",
    "float",
    "decimal",
    "list",
    "tuple",
    "dict",
    "json",
    "url",
    "path",
    "date",
    "datetime",
    "time",
    "timedelta",
    "uuid",
    "enum",
    "log_level",
    "db",
    "db_url",
    "cache",
    "cache_url",
    "email",
    "email_url",
    "search_url",
    "bytes",
}
CAST_OF_METHOD = {"int": "int", "bool": "bool", "float": "float", "decimal": "float"}
# django-environ helpers that read a well-known variable when called without a name.
DEFAULT_VAR = {
    "db": "DATABASE_URL",
    "db_url": "DATABASE_URL",
    "cache": "CACHE_URL",
    "cache_url": "CACHE_URL",
    "email": "EMAIL_URL",
    "email_url": "EMAIL_URL",
    "search_url": "SEARCH_URL",
}


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _kw(call: ast.Call, name: str) -> ast.AST | None:
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


class _Reader:
    def __init__(self, path: str) -> None:
        self.path = path
        self.reads: list[EnvRead] = []

    def add(
        self,
        name: str,
        node: ast.AST,
        scope: str,
        how: str,
        has_default: bool,
        cast: str | None = None,
    ) -> None:
        self.reads.append(
            EnvRead(name, self.path, getattr(node, "lineno", 0), scope, how, has_default, cast)
        )


# --- pydantic-settings ------------------------------------------------------------------


def _settings_classes(tree: ast.Module) -> list[ast.ClassDef]:
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    settings: set[str] = set()
    changed = True
    while changed:  # subclasses of settings classes defined in the same module also count
        changed = False
        for c in classes:
            if c.name in settings:
                continue
            if any(_name(b) == "BaseSettings" or _name(b) in settings for b in c.bases):
                settings.add(c.name)
                changed = True
    return [c for c in classes if c.name in settings]


def _settings_prefix(cls: ast.ClassDef) -> str:
    for stmt in cls.body:
        # model_config = SettingsConfigDict(env_prefix="APP_")
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if any(_name(t) == "model_config" for t in targets) and isinstance(
                stmt.value, ast.Call
            ):
                p = _const_str(_kw(stmt.value, "env_prefix"))
                if p is not None:
                    return p
            if isinstance(stmt.value, ast.Dict):
                for k, v in zip(stmt.value.keys, stmt.value.values):
                    if _const_str(k) == "env_prefix" and _const_str(v) is not None:
                        return _const_str(v)  # type: ignore[return-value]
        # pydantic v1: class Config: env_prefix = "APP_"
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
            for s in stmt.body:
                if isinstance(s, ast.Assign) and any(_name(t) == "env_prefix" for t in s.targets):
                    p = _const_str(s.value)
                    if p is not None:
                        return p
    return ""


def _aliases(call: ast.Call) -> list[str]:
    for key in ("validation_alias", "alias", "env"):
        v = _kw(call, key)
        if v is None:
            continue
        if _const_str(v):
            return [_const_str(v)]  # type: ignore[list-item]
        if isinstance(v, ast.Call) and _name(v.func) == "AliasChoices":
            return [s for a in v.args if (s := _const_str(a))]
        if isinstance(v, (ast.List, ast.Tuple, ast.Set)):
            return [s for a in v.elts if (s := _const_str(a))]
    return []


def _pydantic(tree: ast.Module, r: _Reader) -> None:
    classes = _settings_classes(tree)
    by_name = {c.name: c for c in classes}

    def prefix_of(cls: ast.ClassDef, depth: int = 0) -> str:
        own = _settings_prefix(cls)
        if own or depth > 10:
            return own
        for b in cls.bases:  # inherit the prefix of a settings parent in the same module
            parent = by_name.get(_name(b))
            if parent is not None:
                return prefix_of(parent, depth + 1)
        return ""

    for cls in classes:
        prefix = prefix_of(cls)
        for stmt in cls.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            field = stmt.target.id
            if field == "model_config" or field.startswith("_"):
                continue
            value = stmt.value
            has_default = value is not None
            names = [f"{prefix}{field}".upper()]
            if isinstance(value, ast.Call) and _name(value.func) == "Field":
                aliases = _aliases(value)
                if aliases:
                    names = aliases
                first = value.args[0] if value.args else _kw(value, "default")
                has_default = (
                    first is not None
                    and not (isinstance(first, ast.Constant) and first.value is Ellipsis)
                ) or _kw(value, "default_factory") is not None
            ann = ast.unparse(stmt.annotation)
            optional = "None" in ann or "Optional" in ann
            cast = next((c for c in ("int", "float", "bool") if ann == c), None)
            for n in names:
                r.add(n, stmt, cls.name, "pydantic", has_default or optional, cast)


# --- django-environ / environs / decouple ------------------------------------------------


def _env_objects(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Names bound to Env() instances, and names usable as decouple's ``config``."""
    env_objs: set[str] = set()
    decouple: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "decouple":
            for a in node.names:
                if a.name == "config":
                    decouple.add(a.asname or "config")
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            fname = _name(node.value.func)
            for t in node.targets:
                if not isinstance(t, ast.Name):
                    continue
                if fname == "Env":
                    env_objs.add(t.id)
                elif fname in {"AutoConfig", "Config"}:
                    decouple.add(t.id)
    return env_objs, decouple


def _env_libs(tree: ast.Module, r: _Reader) -> None:
    env_objs, decouple = _env_objects(tree)
    if not env_objs and not decouple:
        return
    scope_of: dict[ast.AST, str] = {}

    def walk(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            s = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                s = f"{scope}.{child.name}" if scope != "<module>" else child.name
            scope_of[child] = s
            walk(child, s)

    walk(tree, "<module>")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        scope = scope_of.get(node, "<module>")
        # environ.Env(DEBUG=(bool, False)) declares variables with casts and defaults.
        if _name(f) == "Env" and node.keywords:
            for k in node.keywords:
                if k.arg and isinstance(k.value, ast.Tuple) and k.value.elts:
                    cast = (
                        _name(k.value.elts[0])
                        if _name(k.value.elts[0]) in {"int", "bool", "float"}
                        else None
                    )
                    r.add(k.arg, node, scope, "django-environ", len(k.value.elts) > 1, cast)
            continue
        target = None
        method = None
        if isinstance(f, ast.Name) and (f.id in env_objs or f.id in decouple):
            target, method = f.id, None
        elif (
            isinstance(f, ast.Attribute)
            and isinstance(f.value, ast.Name)
            and f.value.id in env_objs
            and f.attr in ENV_METHODS
        ):
            target, method = f.value.id, f.attr
        if target is None:
            continue
        name = _const_str(node.args[0]) if node.args else _const_str(_kw(node, "var"))
        if name is None and method in DEFAULT_VAR:
            name = DEFAULT_VAR[method]
        if not name:
            continue
        has_default = _kw(node, "default") is not None
        if method is not None and len(node.args) > 1:
            has_default = True  # env.int("PORT", 8000)
        cast = CAST_OF_METHOD.get(method or "")
        if target in decouple:
            c = _kw(node, "cast")
            cast = _name(c) if _name(c) in {"int", "bool", "float"} else None
            how = "decouple"
        else:
            how = "env-lib"
        r.add(name, node, scope, how, has_default, cast)


def config_library_reads(tree: ast.Module, path: str) -> list[EnvRead]:
    r = _Reader(path)
    _pydantic(tree, r)
    _env_libs(tree, r)
    return r.reads
