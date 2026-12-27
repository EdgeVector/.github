"""Verify installed discovery without printing skill content or launching the app."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess


def read_skills(*args):
    result = subprocess.run(
        ["lastdb", "app", "skills", *args, "--json"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=60, check=True,
    )
    return json.loads(result.stdout)


def verify(app, revision):
    installed = read_skills("list", app)
    if installed["app_id"] != app or installed["sha"] != revision:
        raise ValueError("skill listing differs from installation receipt")
    entries = installed["skills"]
    if not entries:
        raise ValueError("no skills in the installed release")
    matching = [item for item in read_skills("list")["items"] if item["app_id"] == app]
    if matching != [installed]:
        raise ValueError("global discovery differs from the installed listing")
    seen = set()
    for entry in entries:
        name = entry["name"]
        if not re.fullmatch("[a-z0-9][a-z0-9-]*", name) or name in seen:
            raise ValueError("invalid or repeated skill name")
        seen.add(name)
        opened = read_skills("show", app, name)
        if (opened["app_id"] != app or opened["sha"] != revision
                or opened["app_version"] != installed["app_version"]
                or opened["skill"] != entry or not opened["markdown"].strip()):
            raise ValueError("unreadable or mismatched installed skill")
    return len(entries)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("app")
    cli.add_argument("revision")
    args = cli.parse_args()
    if not re.fullmatch("[a-z][a-z0-9-]{0,63}", args.app) or not re.fullmatch("[a-f0-9]{40}", args.revision):
        cli.error("expected an app id and receipt SHA")
    try:
        count = verify(args.app, args.revision)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        raise SystemExit("Installed skill discovery, receipt or content check failed") from None
    result = {"app": args.app, "installed_sha": args.revision, "installed_skills": count}
    print(json.dumps(result, sort_keys=True))
    if "GITHUB_OUTPUT" in os.environ:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print(f"installed-skills={count}", file=output)
            print(f"installed-sha={args.revision}", file=output)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
            print(f"Discovered and opened {count} skills from signed {args.app} at {args.revision}.", file=stream)


if __name__ == "__main__":
    main()
