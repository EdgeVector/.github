"""Require the installed release and its dependencies to match the signed catalog."""
from __future__ import annotations

import json
import os

from registry_verify import CALLER, fetch_signed_list, find_listed_sha
from semver_range import semver_satisfies


def checked_apps(raw: str, api_version: int, app_id: str, deps: dict[str, str], env_name: str, shared) -> dict:
    report = json.loads(raw)
    rows = report.get("items") if isinstance(report, dict) else report
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise SystemExit(f"{CALLER}: invalid app status response")
    apps = {row["app"]: row for row in rows}
    if len(apps) != len(rows) or app_id not in apps or not deps.keys() <= apps.keys():
        raise SystemExit(f"{CALLER}: missing or duplicate app or dependency status for '{app_id}'")
    for name, row in apps.items():
        if row.get("state") != "current" or row.get("probe") is not None:
            raise SystemExit(f"{CALLER}: '{name}' did not pass app status --check")
        if api_version >= 6:
            receipt = row.get("receipt") or {}
            if (receipt.get("app_id") != name or receipt.get("sha") != row.get("installed_release")
                    or receipt.get("trust") != "pinned" or not receipt.get("trust_key")
                    or receipt.get("app_api_version") != api_version
                    or receipt.get("channel") not in (("next",) if name == app_id else ("next", "stable"))):
                raise SystemExit(f"{CALLER}: '{name}' has no matching pinned API {api_version} receipt")
    if deps and (api_version >= 6 or os.environ.get("CANDIDATE_VERSION")):
        # A next install resolves its own dependency closure. Verify the actual
        # revisions used by this candidate are also available to stable users.
        stable = fetch_signed_list(env_name, shared, channel="stable", api_version=api_version)
        for name, dep in apps.items():
            if name == app_id:
                continue
            spec = deps.get(name)
            version = dep["receipt"]["listing"]["app_version"]
            if ((spec is not None and not semver_satisfies(version, spec))
                    or find_listed_sha(stable, name, version) != dep["installed_release"]):
                raise SystemExit(f"{CALLER}: '{name}' does not match an eligible signed stable release")
    return apps[app_id]
