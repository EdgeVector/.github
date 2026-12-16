#!/usr/bin/env python3
"""Compare an app's declared app_api_version with a LastDB release's APP_API_VERSION."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

CALLER = "app-api-compat"
APP_API_RE = re.compile(
    r"^\s*pub\s+const\s+APP_API_VERSION\s*:\s*u32\s*=\s*([^;]+);",
    re.MULTILINE,
)
APP_API_MACRO_RE = re.compile(
    r"^\s*macro_rules!\s+app_api_version\s*\{\s*\(\s*\)\s*=>\s*"
    r"\{\s*([1-9][0-9]*)\s*\}\s*;?\s*\}",
    re.MULTILINE,
)
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RS = "contracts/lastdb_api/src/version.rs"
LASTDB_REPO = "EdgeVector/lastdb"
HOMEBREW_REPO = "EdgeVector/homebrew-lastdb"
WAITING_PREFIX = "waiting for stable:"


class WaitingForStable(Exception):
    """Stable LastDB is behind the app's declared app_api_version."""

    def __init__(self, needs: int, has: int | str, detail: str = ""):
        self.needs = needs
        self.has = has
        self.detail = detail
        super().__init__(waiting_message(needs, has, detail))


def waiting_message(needs: int, has: int | str, detail: str = "") -> str:
    base = f"{WAITING_PREFIX} needs {needs}, stable has {has}"
    return f"{base} ({detail})" if detail else base


def read_manifest_app_api(manifest_path: Path, caller: str = CALLER) -> int | None:
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{caller}: cannot read {manifest_path}: {exc}") from None
    value = data.get("app_api_version")
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise SystemExit(
            f"{caller}: {manifest_path} has invalid app_api_version "
            "(strict contracts require a positive integer)"
        )
    return value


def _gh_api(path: str, token: str) -> object:
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "edgevector-app-api-compat",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return json.loads(reply.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"{CALLER}: GitHub API {path} failed ({exc.code}): {body}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise SystemExit(f"{CALLER}: GitHub API {path} failed: {exc}") from None


def _gh_cli_json(args: list[str]) -> object:
    try:
        raw = subprocess.check_output(["gh", *args], text=True, timeout=60)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"{CALLER}: gh {' '.join(args)} failed: {exc}") from None
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise SystemExit(f"{CALLER}: gh returned non-JSON: {exc}") from None


def parse_app_api_from_version_rs(text: str) -> int:
    """Read a legacy literal or the same macro used by the app route prefix."""
    values = APP_API_RE.findall(text)
    if len(values) != 1:
        raise SystemExit(f"{CALLER}: expected one APP_API_VERSION in {VERSION_RS}")
    expression = values[0].strip()
    if re.fullmatch(r"[1-9][0-9]*", expression):
        return int(expression)
    if re.fullmatch(r"app_api_version!\s*\(\s*\)", expression):
        versions = APP_API_MACRO_RE.findall(text)
        if len(versions) == 1:
            return int(versions[0])
    raise SystemExit(f"{CALLER}: cannot resolve APP_API_VERSION in {VERSION_RS}")


def app_api_for_revision(revision: str, token: str = "") -> int:
    if not SHA40_RE.fullmatch(revision):
        raise SystemExit(f"{CALLER}: revision must be a 40-character commit SHA")
    auth = token or os.environ.get("GH_TOKEN", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()
    path = f"/repos/{LASTDB_REPO}/contents/{VERSION_RS}?ref={revision}"
    payload = _gh_api(path, auth)
    if not isinstance(payload, dict) or payload.get("encoding") != "base64":
        raise SystemExit(f"{CALLER}: unexpected contents reply for {VERSION_RS} at {revision[:12]}")
    import base64

    try:
        text = base64.b64decode(payload["content"]).decode("utf-8")
    except (KeyError, ValueError) as exc:
        raise SystemExit(f"{CALLER}: cannot decode {VERSION_RS} at {revision[:12]}: {exc}") from None
    return parse_app_api_from_version_rs(text)


def latest_homebrew_stable() -> tuple[str, str, str]:
    """Return (tag, version, source_git_oid) for the newest Homebrew stable release."""
    release = _gh_cli_json(
        [
            "release", "view", "-R", HOMEBREW_REPO,
            "--json", "tagName,isDraft,isPrerelease",
        ]
    )
    if not isinstance(release, dict):
        raise SystemExit(f"{CALLER}: unexpected release view reply from {HOMEBREW_REPO}")
    if release.get("isDraft") or release.get("isPrerelease"):
        raise SystemExit(f"{CALLER}: newest {HOMEBREW_REPO} release is draft or prerelease")
    tag = str(release.get("tagName") or "")
    if not tag:
        raise SystemExit(f"{CALLER}: {HOMEBREW_REPO} release has no tag")
    # Download only the tiny manifest via gh (no full tarball).
    import tempfile

    scratch = Path(tempfile.mkdtemp(prefix="ldb-api-compat-"))
    try:
        subprocess.check_call(
            [
                "gh", "release", "download", tag, "-R", HOMEBREW_REPO,
                "-D", str(scratch),
                "-p", "lastdb-aarch64-apple-darwin.manifest.json",
            ],
            timeout=60,
            stdout=subprocess.DEVNULL,
        )
        manifest = json.loads(
            (scratch / "lastdb-aarch64-apple-darwin.manifest.json").read_text(encoding="utf-8")
        )
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        raise SystemExit(f"{CALLER}: cannot read Homebrew stable manifest: {exc}") from None
    finally:
        import shutil

        shutil.rmtree(scratch, ignore_errors=True)
    version = str(manifest.get("version") or "")
    revision = str(manifest.get("source_git_oid") or "")
    if not version or not SHA40_RE.fullmatch(revision):
        raise SystemExit(f"{CALLER}: Homebrew stable manifest missing version or source_git_oid")
    if tag != f"v{version}":
        raise SystemExit(f"{CALLER}: Homebrew tag {tag} does not match version {version}")
    return tag, version, revision


def homebrew_stable_app_api(token: str = "") -> tuple[int, str, str]:
    """Return (app_api_version, lastdb_version, tag) for Homebrew stable."""
    tag, version, revision = latest_homebrew_stable()
    return app_api_for_revision(revision, token), version, tag


def decide(
    *,
    channel: str,
    release_app_api: int,
    required_app_api: int | None,
    release_label: str,
) -> tuple[bool, str]:
    """Return (compatible, message). Nightly mismatches fail; stable mismatches wait."""
    if required_app_api is None:
        return True, f"{channel} app API {release_app_api} ({release_label}); no app_api_version declared"
    if required_app_api == release_app_api:
        return True, (
            f"{channel} app API {release_app_api} matches lastdb-app.json "
            f"app_api_version ({release_label})"
        )
    if channel == "stable":
        return False, waiting_message(required_app_api, release_app_api, release_label)
    raise SystemExit(
        f"{CALLER}: development gate failed: needs app API {required_app_api}, "
        f"{channel} has {release_app_api} ({release_label})"
    )


def write_github_output(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")


def write_summary(line: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    print(line, flush=True)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=("stable", "nightly"), required=True)
    parser.add_argument("--revision", required=True, help="LastDB source commit of the release")
    parser.add_argument("--version", default="", help="Release version string for messages")
    parser.add_argument("--tag", default="", help="Release tag for messages")
    parser.add_argument(
        "--manifest",
        default="lastdb-app.json",
        help="App manifest that declares app_api_version (empty to skip the check)",
    )
    parser.add_argument(
        "--required-app-api",
        type=int,
        default=0,
        help="Override manifest app_api_version; 0 means read the manifest",
    )
    args = parser.parse_args(argv)

    required: int | None
    if args.required_app_api > 0:
        required = args.required_app_api
    elif args.manifest.strip():
        required = read_manifest_app_api(Path(args.manifest.strip()))
    else:
        required = None

    release_api = app_api_for_revision(args.revision)
    label = args.tag or args.version or args.revision[:12]
    if args.version and args.tag:
        label = f"{args.tag} / {args.version}"
    elif args.version:
        label = args.version
    compatible, message = decide(
        channel=args.channel,
        release_app_api=release_api,
        required_app_api=required,
        release_label=label,
    )
    write_github_output("compatible", "true" if compatible else "false")
    write_github_output("app-api-version", str(release_api))
    write_github_output("required-app-api-version", "" if required is None else str(required))
    write_github_output("waiting", "false" if compatible else "true")
    write_github_output("waiting-message", message if not compatible else "")
    write_summary(message)
    if not compatible:
        # Neutral success for the release gate: do not fail the step.
        print(f"::notice title=LastDB stable::{message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
