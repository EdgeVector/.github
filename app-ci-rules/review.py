#!/usr/bin/env python3
"""Compare a weekly SDK candidate with local app inputs and optional GitHub evidence."""

from __future__ import annotations

import argparse
from contextlib import chdir
import json
from pathlib import Path
import re
import subprocess
import sys

import sdk


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], text=True, timeout=20).strip()


def version(value):
    if not isinstance(value, str) or not re.fullmatch(sdk.VERSION, value):
        raise ValueError("expected X.Y.Z")
    return tuple(map(int, value.split(".")))


def checks(repo, revision):
    """Look up actual product command steps. A waiting stable job can be green."""
    def api(route):
        return json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repo}/actions/{route}"], timeout=30, stderr=subprocess.DEVNULL,
        ))

    runs = api(f"workflows/ci-required.yml/runs?head_sha={revision}&per_page=20")
    matches = [run for run in runs["workflow_runs"] if run["head_sha"] == revision
               and run["event"] in ("push", "pull_request") and (run.get("head_repository") or {}).get("full_name") == repo]
    if not matches:
        return {"status": "unknown"}
    run = max(matches, key=lambda item: item["id"])
    jobs = api(f"runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    if jobs["total_count"] != len(jobs["jobs"]):
        raise ValueError("incomplete job list")
    gates = {}
    for lane in ("nightly", "stable"):
        selected = [job for job in jobs["jobs"] if job["name"].endswith(f"on LastDB {lane}")]
        gates[lane] = bool(selected) and all(
            job["conclusion"] == "success" and any(
                step["name"] == PRODUCT_STEPS[lane] and step["conclusion"] == "success" for step in job["steps"]
            ) for job in selected
        )
    passed = run["conclusion"] == "success" and all(gates.values()) and any(
        j["name"] == "ci-required" and j["conclusion"] == "success" for j in jobs["jobs"]
    )
    return {"status": "passed" if passed else "unconfirmed", "run": run["html_url"], **gates}


PRODUCT_STEPS = {"nightly": "Development gate command", "stable": "Release gate command"}


def inspect(root, baseline, candidate, owner):
    files = set(git(root, "ls-files", "-z").split("\0")) - {""}
    with chdir(root):
        row, _ = sdk.inspect_app(files, sdk.tracked_text(files))
    issues = []
    if row["app_api_version"] != baseline["app_api_version"]:
        issues.append("API mismatch")
    if not row["declared_skills"]:
        issues.append("no skill declared")
    for kind in ("npm", "cargo"):
        pin = row["sdks"].get(kind)
        if not pin:
            continue
        if version(pin) < version(baseline["starter_sdk_version"]):
            issues.append(f"{kind} behind starter")
        if pin != candidate:
            issues.append(f"{kind} candidate pending")
    row["ci"] = {"status": "unknown"}
    if owner:
        if git(root, "status", "--porcelain") or not re.fullmatch(r"[A-Za-z0-9_.-]+", root.name):
            raise ValueError("use a clean checkout named for its repository")
        row["sha"] = git(root, "rev-parse", "HEAD")
        try:
            row["ci"] = checks(f"{owner}/{root.name}", row["sha"])
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            issues.append("CI evidence unavailable")
    if row["ci"]["status"] != "passed":
        issues.append("isolated product gates unconfirmed")
    row["issues"] = issues
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline", required=True, type=Path)
    cli.add_argument("--candidate", required=True, type=str)
    cli.add_argument("--github-owner", help="read existing CI metadata with gh for clean checkouts")
    cli.add_argument("--expect", help="comma-separated active app IDs required for a complete cohort")
    cli.add_argument("apps", type=Path, nargs="+")
    args = cli.parse_args()
    baseline = json.loads(args.baseline.read_text())
    if version(args.candidate) < version(baseline["starter_sdk_version"]):
        cli.error("candidate precedes starter")
    if args.github_owner and not re.fullmatch("[A-Za-z0-9-]+", args.github_owner):
        cli.error("invalid owner")
    cohort = set(args.expect.split(",")) if args.expect else set()
    rows = []
    for path in args.apps:
        try:
            rows.append(inspect(path.resolve(), baseline, args.candidate, args.github_owner))
        except (OSError, KeyError, ValueError, TypeError, AttributeError, IndexError, subprocess.SubprocessError):
            rows.append({"repository": path.name, "issues": ["unreadable app or invalid SDK inputs"]})
    seen = {row.get("app") for row in rows}
    complete = bool(cohort) and cohort == seen and len(seen) == len(rows)
    passed = complete and all(not row["issues"] for row in rows)
    print(json.dumps({
        "starter": baseline["starter_sdk_version"], "app_api_version": baseline["app_api_version"],
        "candidate": args.candidate, "cohort_complete": complete, "product_evidence_complete": passed,
        "apps": rows,
    }, indent=2, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
