#!/usr/bin/env python3
"""API contract check: OpenAPI drift gate (audit 2026-12-28).

Fails when:
- backend/openapi.json differs from backend.openapi.build_openapi_spec()
  (the checked-in contract is stale), or
- a resource / sub-route dispatched in backend/app.py has no documented
  OpenAPI path, or a documented path's final segment never appears in
  the dispatch source (documented but not implemented), or
- a documented operation lacks summary / responses / x-required-role.

Routes are derived from the dispatch literals in backend/app.py and backend/saas.py
(``resource == "x"``, ``resource in (...)``, ``parts[3] == "y"``) rather
than a hand-maintained list, so adding a route without documenting it
fails here in the same change.

Known drift (ratchet): at the time this gate was added,
POST /v1/sessions/{id}/control was implemented but missing from the
spec. It is reported as a warning while undocumented; once documented
the entry is inert and can be deleted.

Run: python3 qa/openapi-contract-check.py
"""
import importlib.util
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}

KNOWN_DRIFT = {
    "/v1/sessions/{id}/control":
        "implemented in backend/app.py but missing from the OpenAPI spec",
}
# Dispatch aliases that document under a different canonical resource.
RESOURCE_ALIASES = {"tenant-config": "tenant"}


def load_spec_builder():
    spec_path = ROOT / "backend" / "openapi.py"
    module_spec = importlib.util.spec_from_file_location(
        "backend_openapi", spec_path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module.build_openapi_spec


def dispatched_routes(source):
    """Resource names and {id} sub-route names from dispatch literals."""
    resources = set(re.findall(r'resource == "([a-z0-9.-]+)"', source))
    for group in re.findall(r"resource in \(([^)]*)\)", source):
        resources.update(re.findall(r'"([a-z0-9.-]+)"', group))
    resources = {RESOURCE_ALIASES.get(name, name) for name in resources}
    subroutes = set(re.findall(r'parts\[3\] == "([a-z0-9-]+)"', source))
    for group in re.findall(r"parts\[3\] in \(([^)]*)\)", source):
        subroutes.update(re.findall(r'"([a-z0-9-]+)"', group))
    return resources, subroutes


def main():
    failures = []
    warnings = []
    app_source = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
    saas_source = (ROOT / "backend" / "saas.py").read_text(encoding="utf-8")
    transport_source = (ROOT / "backend" / "http_transport.py").read_text(encoding="utf-8")
    # SaaS routes are dispatched in SaaSService, not the bridge. Keep the
    # moved HTTP route-template resource/sub-route checks as well.
    checked_in = json.loads(
        (ROOT / "backend" / "openapi.json").read_text(encoding="utf-8"))
    built = load_spec_builder()()

    if checked_in != built:
        failures.append(
            "backend/openapi.json != build_openapi_spec() — regenerate "
            "the checked-in contract from backend/openapi.py")
    if built.get("openapi") != "3.1.0":
        failures.append(f"unexpected OpenAPI version {built.get('openapi')!r}")

    documented = {}
    for path, item in (built.get("paths") or {}).items():
        methods = {key for key in item if key in HTTP_METHODS}
        documented[path] = methods
        if not methods:
            failures.append(f"{path}: no documented operations")
        for method in methods:
            operation = item[method]
            for field in ("summary", "responses", "x-required-role"):
                if field not in operation:
                    failures.append(
                        f"{method.upper()} {path}: missing {field}")
        # Documented but not implemented: the final static segment must
        # appear as a dispatch literal in backend/app.py.
        segments = [seg for seg in path.split("/")
                    if seg and not seg.startswith("{")]
        dispatch_source = (saas_source if path.startswith("/v1/saas/") else app_source)
        # Health uses a full literal path rather than split segments.
        if segments and not any(literal in dispatch_source for literal in (
                f'"{segments[-1]}"', f"'{segments[-1]}'",
                f'"{path}"', f"'{path}'")):
            failures.append(
                f"{path}: documented but segment {segments[-1]!r} never "
                "appears in backend dispatch")

    resources, subroutes = dispatched_routes(app_source + "\n" + transport_source)
    for resource in sorted(resources):
        prefix = f"/v1/{resource}"
        if not any(path == prefix or path.startswith(prefix + "/")
                   for path in documented):
            failures.append(
                f"{prefix}: dispatched in backend/app.py but not "
                "documented in OpenAPI")
    for subroute in sorted(subroutes):
        candidates = [path for path in documented
                      if path.endswith(f"/{{id}}/{subroute}")]
        if candidates:
            continue
        known = [path for path in KNOWN_DRIFT
                 if path.endswith(f"/{{id}}/{subroute}")]
        if known:
            warnings.append(
                f"known drift {known[0]}: {KNOWN_DRIFT[known[0]]}")
        else:
            failures.append(
                f"sub-route {subroute!r}: dispatched in backend/app.py "
                "but no documented /{id}/" + subroute + " path")

    for warning in warnings:
        print(f"WARN  openapi-contract {warning}")
    for failure in failures:
        print(f"FAIL  openapi-contract {failure}")
    print(f"openapi-contract: {len(documented)} documented paths, "
          f"{len(resources)} dispatched resources, "
          f"{len(subroutes)} dispatched sub-routes, "
          f"{len(warnings)} known drift, {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
