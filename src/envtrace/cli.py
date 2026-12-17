"""envtrace: find the environment variables a project needs and write an empty template.

Commands:
  scan  [PATH]                 print the template (nothing is written)
  write [PATH] [-o FILE]       create FILE, or add missing variables to it (default .env.example)
  check [PATH] [--against F]   exit 1 if required variables are missing from F (for CI)

envtrace reads code only. It never reads the values in your .env files.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from . import __version__
from .project import Report, analyze, keys_in_env_file, render


def _report_json(report: Report) -> str:
    return json.dumps(
        {
            "files_scanned": report.files_scanned,
            "variables": [
                asdict(v) for v in sorted(report.variables.values(), key=lambda v: v.name)
            ],
            "notices": [asdict(n) for n in report.notices],
        },
        indent=1,
    )


def cmd_scan(args) -> int:
    report = analyze(args.path, include_tests=args.include_tests)
    print(_report_json(report) if args.json else render(report), end="" if not args.json else "\n")
    return 0


def cmd_write(args) -> int:
    report = analyze(args.path, include_tests=args.include_tests)
    out = Path(args.output)
    if not out.exists():
        out.write_text(render(report), encoding="utf-8")
        print(f"wrote {len(report.variables)} variables to {out}")
        return 0
    existing = keys_in_env_file(out)
    missing = {n for n in report.variables if n not in existing}
    stale = sorted(existing - set(report.variables))
    if missing:
        block = render(report, only=missing).split("\n", 2)[2]  # drop the header
        with out.open("a", encoding="utf-8") as f:
            f.write(f"\n# ===== Added by envtrace on {date.today().isoformat()} =====\n{block}")
        print(f"added {len(missing)} variables to {out}: {', '.join(sorted(missing))}")
    else:
        print(f"{out} already lists every variable envtrace found")
    if stale:
        print(f"not found in the code (left in place): {', '.join(stale)}")
    return 0


def cmd_check(args) -> int:
    report = analyze(args.path, include_tests=args.include_tests)
    target = Path(args.against)
    if not target.exists():
        print(f"{target} does not exist; run `envtrace write` first", file=sys.stderr)
        return 2
    existing = keys_in_env_file(target)
    missing = sorted(
        v.name
        for v in report.required(strict=args.strict)
        if v.name not in existing and not set(v.alternatives) & existing
    )
    optional_missing = sorted(
        v.name
        for v in report.variables.values()
        if not v.required and not v.is_pattern and v.name not in existing
    )
    if args.json:
        print(json.dumps({"missing_required": missing, "missing_optional": optional_missing}))
    else:
        for n in missing:
            v = report.variables[n]
            print(f"missing (required): {n}  [{v.source}; {', '.join(v.locations[:2])}]")
        for n in optional_missing:
            print(f"missing (optional): {n}")
        if not missing:
            print(f"{target}: all required variables are listed")
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="envtrace", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--version", action="version", version=f"envtrace {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("path", nargs="?", default=".", help="project directory or file")
    common.add_argument("--include-tests", action="store_true", help="also scan test files")

    s = sub.add_parser("scan", parents=[common], help="print the template")
    s.add_argument("--json", action="store_true", help="print findings as JSON")
    s.set_defaults(func=cmd_scan)

    w = sub.add_parser("write", parents=[common], help="create or update the template file")
    w.add_argument("-o", "--output", default=".env.example")
    w.set_defaults(func=cmd_write)

    c = sub.add_parser("check", parents=[common], help="fail if required variables are missing")
    c.add_argument("--against", default=".env.example")
    c.add_argument("--json", action="store_true")
    c.add_argument(
        "--strict",
        action="store_true",
        help="also require variables that are only read inside functions",
    )
    c.set_defaults(func=cmd_check)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
