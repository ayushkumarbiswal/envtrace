"""Detect which SDK integrations a project uses, and which of their env vars it still needs.

Reads the project's own code only: imports, client constructors and literal arguments. An SDK
variable is dropped when the project passes the matching argument explicitly
(``OpenAI(api_key=...)`` means ``OPENAI_API_KEY`` is not read by the SDK).
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path


@dataclass
class Need:
    name: str
    integration: str  # label
    required: bool
    file: str
    line: int
    note: str = ""
    alternatives: list[str] = field(default_factory=list)
    docs: str = ""
    conditional: bool = False  # created inside a function: needed only when that code runs


@dataclass
class Notice:
    integration: str
    file: str
    line: int
    message: str


@lru_cache(maxsize=1)
def load_registry() -> dict:
    text = resources.files("envtrace").joinpath("data/registry.json").read_text(encoding="utf-8")
    return json.loads(text)


def _import_map(tree: ast.Module) -> dict[str, str]:
    """Local name -> fully qualified name, from the module's import statements."""
    m: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    m[a.asname] = a.name
                else:
                    root = a.name.split(".")[0]
                    m.setdefault(root, root)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                m[a.asname or a.name] = f"{node.module}.{a.name}"
    return m


def _qualname(func: ast.AST, imports: dict[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in imports:
        return None
    return ".".join([imports[func.id], *reversed(parts)])


def _matches(integration: dict, qual: str) -> bool:
    if any(qual.startswith(p) for p in integration.get("call_prefixes", [])):
        return True
    modules = [integration["module"], *integration.get("also_modules", [])]
    last = qual.rsplit(".", 1)[-1]
    for mod in modules:
        if qual != mod and not qual.startswith(mod + "."):
            continue
        if "suffix" in integration and last.endswith(integration["suffix"]):
            return True
        if last in integration.get("names", []):
            return True
    return False


def _passed(call: ast.Call, var: dict) -> bool:
    """True when the project supplies this value itself, so the SDK will not read the env var."""
    kws = {k.arg for k in call.keywords if k.arg}
    if kws & set(var.get("params", [])) or kws & set(var.get("suppressed_by", [])):
        return True
    pos = var.get("position")
    return pos is not None and len(call.args) > pos


def _model_of(call: ast.Call, integ: dict, consts: dict[str, str] | None = None) -> str | None:
    """The literal model string, prefixed with an explicit provider argument when given."""
    model = next((k.value for k in call.keywords if k.arg == "model"), None)
    if model is None and call.args:
        model = call.args[0]
    text = model.value if isinstance(model, ast.Constant) and isinstance(model.value, str) else None
    if text is None and isinstance(model, ast.Name) and consts:
        text = consts.get(model.id)  # DEFAULT_MODEL = "anthropic/claude-..."
    pkw = integ.get("provider_kw")
    if pkw:
        prov = next((k.value for k in call.keywords if k.arg == pkw), None)
        if isinstance(prov, ast.Constant) and isinstance(prov.value, str):
            return f"{prov.value}:{text or ''}"
    return text


def _uses(tree: ast.Module):
    """Calls, plus bare decorators such as ``@cl.oauth_callback`` (treated as a call with no args)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node, node.func
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for d in node.decorator_list:
                if isinstance(d, (ast.Name, ast.Attribute)):
                    yield ast.Call(func=d, args=[], keywords=[], lineno=d.lineno), d


def detect(tree: ast.Module, path: str) -> tuple[list[Need], list[Notice]]:
    reg = load_registry()["integrations"]
    imports = _import_map(tree)
    if not imports:
        return [], []
    needs: list[Need] = []
    notices: list[Notice] = []
    consts = {
        t.id: n.value.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
        for t in n.targets
        if isinstance(t, ast.Name)
    }

    # Line spans of branch bodies (if/else, match cases, except handlers), excluding
    # `if __name__ == "__main__":` guards.
    branches: list[tuple[int, int]] = []
    for b in ast.walk(tree):
        if isinstance(b, ast.If) and "__name__" not in ast.unparse(b.test):
            for body in (b.body, b.orelse):
                if body:
                    branches.append((body[0].lineno, body[-1].end_lineno or body[-1].lineno))
        elif isinstance(b, (ast.match_case, ast.ExceptHandler)) and b.body:
            branches.append((b.body[0].lineno, b.body[-1].end_lineno or b.body[-1].lineno))

    def inside_function(line: int) -> bool:  # kept name: "only needed on some code paths"
        return any(a <= line <= b for a, b in branches)

    def emit(integ: dict, var_specs: list, node: ast.Call) -> None:
        for var in var_specs:
            if _passed(node, var):
                continue
            needs.append(
                Need(
                    var["name"],
                    integ["label"],
                    var.get("required", False),
                    path,
                    node.lineno,
                    var.get("note", ""),
                    var.get("alternatives", []),
                    integ.get("docs", ""),
                    conditional=inside_function(node.lineno),
                )
            )

    # Integrations switched on just by importing a package (e.g. LangSmith tracing settings).
    imported = set(imports.values())
    for integ in reg:
        prefixes = integ.get("import_prefixes")
        if not prefixes:
            continue
        hit = next((m for m in imported for p in prefixes if m == p or m.startswith(p + ".")), None)
        if hit:
            line = next(
                (n.lineno for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))), 1
            )
            emit(
                integ,
                integ.get("vars", []),
                ast.Call(func=ast.Name("x"), args=[], keywords=[], lineno=line),
            )

    for node, func in _uses(tree):
        qual = _qualname(func, imports)
        if not qual:
            continue
        for integ in reg:
            if integ.get("import_prefixes") or not _matches(integ, qual):
                continue
            if integ.get("only_if_no_args") and (node.args or node.keywords):
                continue
            var_specs = integ.get("vars", [])
            if "model_routing" in integ:
                model = _model_of(node, integ, consts)
                if model is None:
                    notices.append(
                        Notice(
                            integ["label"],
                            path,
                            node.lineno,
                            "model is not a literal, so its provider keys "
                            "cannot be worked out; add them by hand",
                        )
                    )
                    continue
                route = next(
                    (
                        r
                        for r in integ["model_routing"]
                        if any(model.startswith(p) for p in r["prefixes"])
                    ),
                    None,
                )
                if route is None:
                    notices.append(
                        Notice(
                            integ["label"],
                            path,
                            node.lineno,
                            f"no registry entry for model '{model}'",
                        )
                    )
                    continue
                var_specs = route["vars"]
            emit(integ, var_specs, node)
    return needs, notices


def detect_file(path: Path | str) -> tuple[list[Need], list[Notice]]:
    p = Path(path)
    try:
        tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return [], []
    return detect(tree, str(p))
