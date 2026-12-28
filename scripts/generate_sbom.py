#!/usr/bin/env python3
"""Generate a CycloneDX SBOM from the pinned dependency manifests.

Dependency-free and deterministic (no timestamp): the same manifests
always produce byte-identical output, so CI can run ``--check`` and fail
when docs/sbom.cdx.json is stale. Sources: agent/requirements.txt,
backend/requirements.txt (direct pins only — see docs/SBOM.md for the
transitive-lockfile gap) and package.json devDependencies (JS tooling,
fully locked by package-lock.json).

Usage:
    python3 scripts/generate_sbom.py           # write docs/sbom.cdx.json
    python3 scripts/generate_sbom.py --check   # exit 1 if stale/missing
"""
import hashlib
import json
import pathlib
import re
import sys
from typing import Any

ROOT = pathlib.Path(__file__).parent.parent
OUT = ROOT / "docs" / "sbom.cdx.json"
REQ_FILES = ("agent/requirements.txt", "backend/requirements.txt")
PIN_RE = re.compile(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;]+)")


def parse_requirements(path: pathlib.Path, source: str) -> list:
    components = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = PIN_RE.match(line)
        if not match:
            raise SystemExit(f"{source}: unpinned/unparsed requirement: {line!r}")
        name = match.group(1).lower().replace("_", "-")
        version = match.group(3)
        extras = (match.group(2) or "").strip("[]")
        component: dict[str, Any] = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:pypi/{name}@{version}",
            "properties": [{"name": "ai-twin:source", "value": source}],
        }
        if extras:
            component["properties"].append(
                {"name": "ai-twin:extras", "value": extras})
        components.append(component)
    return components


def parse_package_json(path: pathlib.Path) -> list:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    components = []
    for section in ("dependencies", "devDependencies"):
        for name, version in sorted((data.get(section) or {}).items()):
            pinned = version.lstrip("^~>=< ")
            components.append({
                "type": "library",
                "name": name,
                "version": pinned,
                "purl": f"pkg:npm/{name}@{pinned}",
                "properties": [
                    {"name": "ai-twin:source", "value": "package.json"},
                    {"name": "ai-twin:scope", "value": section},
                ],
            })
    return components


def build_sbom() -> dict:
    merged: dict[str, dict[str, Any]] = {}
    for source in REQ_FILES:
        for component in parse_requirements(ROOT / source, source):
            key = component["purl"]
            if key in merged:
                props = merged[key]["properties"]
                for prop in component["properties"]:
                    if prop not in props:
                        props.append(prop)
            else:
                merged[key] = component
    for component in parse_package_json(ROOT / "package.json"):
        merged.setdefault(component["purl"], component)
    lock = ROOT / "package-lock.json"
    if lock.exists():
        for path, meta in (json.loads(lock.read_text()).get("packages") or {}).items():
            if path.startswith("node_modules/") and meta.get("version"):
                name = path.split("node_modules/")[-1]
                merged.setdefault(f"pkg:npm/{name}@{meta['version']}", {
                    "type": "library", "name": name, "version": meta["version"],
                    "purl": f"pkg:npm/{name}@{meta['version']}",
                    "properties": [{"name": "ai-twin:source", "value": "package-lock.json"}]})
    components = [merged[key] for key in sorted(merged)]
    for component in components:
        component["properties"].sort(key=lambda p: (p["name"], p["value"]))
    digest = hashlib.sha256(
        json.dumps(components, sort_keys=True).encode("utf-8")).hexdigest()
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{digest[:8]}-{digest[8:12]}-"
                        f"{digest[12:16]}-{digest[16:20]}-{digest[20:32]}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "viswatra-ai-twin",
                "properties": [{
                    "name": "ai-twin:note",
                    "value": "Direct pins only for Python; see docs/SBOM.md",
                }],
            },
            "tools": [{"vendor": "ai-twin", "name": "generate_sbom.py"}],
        },
        "components": components,
    }


def render() -> str:
    return json.dumps(build_sbom(), indent=2, sort_keys=False) + "\n"


def main(argv: list) -> int:
    text = render()
    if "--check" in argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("FAIL  docs/sbom.cdx.json is stale — run "
                  "python3 scripts/generate_sbom.py")
            return 1
        print("PASS  docs/sbom.cdx.json is up to date")
        return 0
    OUT.write_text(text, encoding="utf-8")
    count = len(build_sbom()["components"])
    print(f"Wrote {OUT.relative_to(ROOT)} ({count} components)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
