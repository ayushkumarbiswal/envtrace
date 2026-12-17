"""Research tool: list the env vars an installed SDK reads, to draft registry entries.

Usage: python tools/discover.py <distribution> [site-packages-dir]
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from envtrace.models import EnvRead
from envtrace.scanner import ENV_NAME, scan_file, string_constants

EXCLUDED_DIRS = {
    "tests",
    "test",
    "testing",
    "examples",
    "example",
    "scripts",
    "benchmarks",
    "docs",
    "_vendor",
    "vendor",
    "vendored",
    "cli",
    "_cli",
    "proxy",
    "integrations",
}
EXCLUDED_FILES = {"conftest.py", "setup.py", "__main__.py"}

BLOCKED_NAMES = {
    "PATH",
    "HOME",
    "USER",
    "USERNAME",
    "SHELL",
    "TERM",
    "PWD",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "NO_COLOR",
    "FORCE_COLOR",
    "CI",
    "COLUMNS",
    "LINES",
    "TZ",
    "EDITOR",
    "PAGER",
    "DISPLAY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
}
BLOCKED_PREFIXES = ("PYTHON", "PIP_", "LC_", "XDG_", "GITHUB_", "RUNNER_", "PYTEST", "UV_", "CONDA")
NOISY_WORDS = re.compile(r"DEBUG|LOG|TRACE|TELEMETRY|DISABLE|VERBOSE|COLOR|CACHE|TIMEOUT|RETR")
SECRET_WORDS = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|DSN|CREDENTIAL|AUTH")
CONFIG_WORDS = re.compile(
    r"URL|URI|ENDPOINT|HOST|BASE|REGION|VERSION|PROJECT|ORG|DEPLOYMENT|ACCOUNT"
)


def name_kind(name: str) -> str:
    if SECRET_WORDS.search(name):
        return "secret"
    if CONFIG_WORDS.search(name):
        return "config"
    return "other"


def is_blocked(name: str) -> bool:
    return (
        name in BLOCKED_NAMES or name.startswith(BLOCKED_PREFIXES) or bool(NOISY_WORDS.search(name))
    )


@dataclass
class DistScan:
    dist: str
    version: str
    reads: list[EnvRead] = field(default_factory=list)
    module_of: dict[str, str] = field(default_factory=dict)  # file -> module
    reachable: set[str] = field(default_factory=set)  # modules reachable from the package root
    roots: list[str] = field(default_factory=list)


def _module_name(rel: Path) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path, module: str, is_pkg: bool) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return set()
    package = module if is_pkg else module.rpartition(".")[0]
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            out.add(target)
            out.update(f"{target}.{a.name}" for a in node.names)
    return out


def scan_distribution(
    dist_name: str, site: Path, entry_modules: set[str] | None = None
) -> DistScan:
    """Scan one installed distribution.

    ``entry_modules`` are the modules the project (or another dependency) actually imports;
    reachability starts from them. Without it, it starts from the top-level package only.
    """
    dist = (
        metadata.distribution(dist_name)
        if site is None
        else next(
            d
            for d in metadata.distributions(path=[str(site)])
            if d.metadata["Name"].lower().replace("_", "-") == dist_name.lower()
        )
    )
    result = DistScan(dist_name, dist.version)
    files = [f for f in (dist.files or []) if f.suffix == ".py"]
    modules: dict[str, Path] = {}
    for f in files:
        full = Path(dist.locate_file(f))
        modules[_module_name(Path(str(f)))] = full
    # Package-wide table of env-shaped constants, so `os.environ.get(Vars.AZURE_CLIENT_ID)` in one
    # module resolves to a name defined in another.
    shared: dict[str, str] = {}
    for full in modules.values():
        try:
            tree = ast.parse(full.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError, OSError):
            continue
        for k, v in string_constants(tree).items():
            if ENV_NAME.match(v):
                shared.setdefault(k, v)
    for mod, full in modules.items():
        result.module_of[str(full)] = mod
        result.reads.extend(scan_file(full, extra_consts=shared))
    # Reachability from each top-level package's __init__.
    roots = sorted({m.split(".")[0] for m in modules if "." not in m and m in modules})
    result.roots = roots
    graph: dict[str, set[str]] = defaultdict(set)
    for mod, path in modules.items():
        is_pkg = path.name == "__init__.py"
        for imp in _imports(path, mod, is_pkg):
            # Importing a.b.c also runs a and a.b.
            parts = imp.split(".")
            for i in range(1, len(parts) + 1):
                cand = ".".join(parts[:i])
                if cand in modules:
                    graph[mod].add(cand)
    starts = set(roots) | {m for m in (entry_modules or set()) if m in modules}
    seen: set[str] = set(starts)
    queue = deque(starts)
    while queue:
        m = queue.popleft()
        for n in graph[m]:
            if n not in seen:
                seen.add(n)
                queue.append(n)
    result.reachable = seen
    return result


def imported_modules(dist_name: str, site: Path, prefix: str) -> set[str]:
    """Modules under ``prefix`` that another distribution's code imports (e.g. boto3 -> botocore)."""
    dist = next(
        d
        for d in metadata.distributions(path=[str(site)])
        if d.metadata["Name"].lower().replace("_", "-") == dist_name.lower()
    )
    out: set[str] = set()
    for f in dist.files or []:
        if f.suffix != ".py":
            continue
        path = Path(dist.locate_file(f))
        mod = _module_name(Path(str(f)))
        for imp in _imports(path, mod, path.name == "__init__.py"):
            if imp == prefix or imp.startswith(prefix + "."):
                out.add(imp)
    return out


def _path_excluded(module: str) -> bool:
    parts = module.split(".")
    return any(p in EXCLUDED_DIRS for p in parts[1:])


def _private_module(module: str) -> bool:
    return any(p.startswith("_") and not p.startswith("__") for p in module.split(".")[1:])


def filter_stages(scan: DistScan) -> list[tuple[str, set[str]]]:
    """Apply filters in order and return the set of unique names left after each stage."""
    reads = [r for r in scan.reads]
    stages: list[tuple[str, set[str]]] = [("raw", {r.name for r in reads})]

    def mod(r: EnvRead) -> str:
        return scan.module_of.get(r.file, "")

    reads = [
        r for r in reads if not _path_excluded(mod(r)) and Path(r.file).name not in EXCLUDED_FILES
    ]
    stages.append(("1 path exclusions", {r.name for r in reads}))
    reads = [r for r in reads if mod(r) in scan.reachable]
    stages.append(("2 reachable from package root", {r.name for r in reads}))
    reads = [r for r in reads if not is_blocked(r.name)]
    stages.append(("3 block lists", {r.name for r in reads}))
    reads = [r for r in reads if not (r.how == "candidate" and name_kind(r.name) == "other")]
    stages.append(("4 drop unshaped candidates", {r.name for r in reads}))
    return stages


def tiers(scan: DistScan, names: set[str]) -> dict[str, list[str]]:
    by_name: dict[str, list[EnvRead]] = defaultdict(list)
    for r in scan.reads:
        if r.name in names:
            by_name[r.name].append(r)
    out: dict[str, list[str]] = {"required": [], "likely": [], "optional": [], "suggested": []}
    for name, rs in sorted(by_name.items()):
        kind = name_kind(name)
        direct = [r for r in rs if r.how != "candidate"]
        if not direct:
            out["suggested"].append(name)
        elif kind in {"secret", "config"} and any(r.required or r.how == "helper" for r in direct):
            out["required" if any(r.required for r in direct) else "likely"].append(name)
        elif kind in {"secret", "config"}:
            out["likely"].append(name)
        else:
            out["optional"].append(name)
    return out


def private_rule_drops(scan: DistScan, names: set[str]) -> set[str]:
    """Names that would be lost if reads in _private modules were ignored."""
    keep = {
        r.name
        for r in scan.reads
        if r.name in names and not _private_module(scan.module_of.get(r.file, ""))
    }
    return names - keep


if __name__ == "__main__":
    import sys

    dist = sys.argv[1]
    site = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    scan = scan_distribution(dist, site)
    final = filter_stages(scan)[-1][1]
    for tier, names in tiers(scan, final).items():
        print(f"{tier} ({len(names)}): {', '.join(names)}")
