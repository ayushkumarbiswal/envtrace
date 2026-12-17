"""Every registry variable must appear in the source of the SDK it is listed for.

Runs against the distributions installed in the site-packages directory given by
ENVTRACE_SDK_SITE (or the current environment). Entries whose SDK is not installed are skipped,
and entries with ``"dist": null`` (read by C libraries such as libpq) are checked by docs only.
"""

import os
from importlib import metadata
from pathlib import Path

import pytest

from envtrace.usage import load_registry


def _dist(name):
    site = os.environ.get("ENVTRACE_SDK_SITE")
    paths = [site] if site else None
    for d in metadata.distributions(path=paths) if paths else metadata.distributions():
        if d.metadata["Name"].lower().replace("_", "-") == name:
            return d
    return None


def _source_text(dist) -> str:
    chunks = []
    for f in dist.files or []:
        if f.suffix == ".py":
            try:
                chunks.append(
                    Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="ignore")
                )
            except OSError:
                pass
    return "\n".join(chunks)


def _names(integ):
    specs = list(integ.get("vars", []))
    for route in integ.get("model_routing", []):
        specs.extend(route["vars"])
    return {v["name"] for v in specs if v.get("verified_by") != "docs"}


def test_routing_entries_reuse_verified_names():
    """Entries that only route to other providers must list names verified elsewhere."""
    integs = load_registry()["integrations"]
    verified = set().union(*(_names(i) for i in integs if i.get("verify") != "other-entries"))
    for i in integs:
        if i.get("verify") == "other-entries":
            assert _names(i) <= verified, (i["id"], _names(i) - verified)


def _cases():
    for integ in load_registry()["integrations"]:
        if not integ.get("dist") or integ.get("verify") == "other-entries":
            continue
        specs = list(integ.get("vars", []))
        for route in integ.get("model_routing", []):
            specs.extend(route["vars"])
        names = sorted({v["name"] for v in specs if v.get("verified_by") != "docs"})
        dists = [integ["dist"], *integ.get("also_dists", [])]
        yield pytest.param(dists, names, id=integ["id"])


@pytest.mark.parametrize(("dist_names", "names"), list(_cases()))
def test_registry_names_exist_in_sdk_source(dist_names, names):
    dists = [_dist(d) for d in dist_names]
    if dists[0] is None:
        pytest.skip(f"{dist_names[0]} not installed")
    text = "\n".join(_source_text(d) for d in dists if d is not None)
    missing = [n for n in names if f'"{n}"' not in text and f"'{n}'" not in text]
    assert not missing, f"{dist_names}: not found in source: {missing}"
