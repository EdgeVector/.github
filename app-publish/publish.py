#!/usr/bin/env python3
"""Daemon-free CI app publishing via a delegated LASTDB_PUBLISH_KEY token."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lastdb_contract import decode_json  # noqa: E402
from github_checks import (
    decode_publish_key,
    dev_environments_raw,
    ensure_canonical_origin,
    fetch_owned,
    fetch_owned_state,
    git_output,
    parse_bool,
    redact,
    require_check_success,
    require_main_tip,
    resolve_registry_api_url,
    set_output,
    write_summary,
)
from qualify import qualify_private, save_existing_private_list  # noqa: E402

CALLER = "app-publish"
STRIP_ENV_KEYS = (
    "LASTDB_HOME",
    "LASTDB_SOCKET",
    "LASTDB_SOCKET_PATH",
    "LASTDB_PUBLISH_KEY",
    "LASTDB_CLOUD_API_KEY",
    "LASTDB_ENV",
    "ENVIRONMENT",
    "LASTDB_CLOUD_ENV",
    "LASTDB_APPS_ROOT",
    "INPUT_DEV_ENVIRONMENTS_JSON",
)


def load_manifest() -> tuple[Path, str, str]:
    manifest_path = Path(os.environ.get("PUBLISH_MANIFEST", "lastdb-app.json")).resolve(strict=True)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    app_id = data.get("app_id", "")
    version = data.get("version", "")
    if not isinstance(app_id, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", app_id):
        raise SystemExit(f"{CALLER}: manifest has missing or invalid app_id")
    if not isinstance(version, str) or not version.strip() or version.strip() != version:
        raise SystemExit(f"{CALLER}: manifest has missing or invalid version")
    return manifest_path, app_id, version


def offer_profile(manifest_path: Path) -> None:
    """A listed version sends no release, so its app profile is sent on its own.

    The profile (display name, category, tags and skills of the manifest) is one per app and
    is not part of a release, so it can change while the version stays the same. A private
    app has no store entry.
    """
    if json.loads(manifest_path.read_text(encoding="utf-8")).get("audience") != "private":
        set_output("send_profile", "true")


def cli_env(raw_token: str, env_name: str, registry_api_url: str, apps_root: Path) -> dict[str, str]:
    """The environment of a daemon-free `lastdb app publish` with the delegated key."""
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV_KEYS}
    env["LASTDB_PUBLISH_KEY"] = raw_token
    env["LASTDB_APPS_ROOT"] = str(apps_root)
    if env_name == "dev":
        raw_dev_json = dev_environments_raw()
        if raw_dev_json and not env.get("LASTDB_DEV_ENVIRONMENTS_JSON", "").strip():
            env["LASTDB_DEV_ENVIRONMENTS_JSON"] = raw_dev_json
        if (
            os.environ.get("LASTDB_REGISTRY_API_URL", "").strip()
            and not env.get("LASTDB_APP_REGISTRY_URL", "").strip()
        ):
            env["LASTDB_APP_REGISTRY_URL"] = registry_api_url
    return env


def mode_check() -> None:
    channel = os.environ.get("PUBLISH_CHANNEL", "next").strip()
    if channel not in ("next", "stable"):
        raise SystemExit(f"{CALLER}: channel must be next or stable")
    manifest_path, app_id, version = load_manifest()
    qualify = parse_bool("QUALIFY_PRIVATE_NEXT", False, CALLER)
    if qualify:
        validate_qualification(channel)
    head_sha = git_output("rev-parse", "HEAD")
    set_output("app_id", app_id)
    set_output("version", version)
    set_output("sha", head_sha)

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if parse_bool("REQUIRE_MAIN_TIP", True, CALLER):
        if not repo:
            raise SystemExit(f"{CALLER}: GITHUB_REPOSITORY is required for require-main-tip")
        if not require_main_tip(repo, head_sha, CALLER, "publish"):
            set_output("should_publish", "false")
            return

    check_name = os.environ.get("REQUIRE_CHECK_NAME", "").strip()
    if check_name:
        if not repo:
            raise SystemExit(f"{CALLER}: GITHUB_REPOSITORY is required for require-check-name")
        require_check_success(repo, head_sha, check_name, CALLER)

    env_name, api_key, scoped_app = decode_publish_key(os.environ.get("LASTDB_PUBLISH_KEY", ""), CALLER)
    if qualify and env_name != "prod":
        raise SystemExit(f"{CALLER}: private next qualification requires a production registry key")
    if scoped_app is not None and scoped_app != app_id:
        raise SystemExit(
            f"{CALLER}: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'"
        )
    registry_api_url = resolve_registry_api_url(env_name, CALLER)

    if parse_bool("SKIP_IF_UNCHANGED", True, CALLER):
        interfaces, tarball_shas = fetch_owned_state(
            registry_api_url, app_id, api_key, CALLER, "edgevector-app-publish"
        )
        matching = [
            row for row in interfaces
            if row.get("channel") == channel and row.get("status") == "listed"
        ]
        same_ver = next((row for row in matching if row.get("app_version") == version), None)
        if same_ver is not None:
            listed_sha = str(same_ver.get("sha") or "")
            if listed_sha.lower() == head_sha.lower():
                if tarball_shas is None or listed_sha.lower() in tarball_shas:
                    write_summary(
                        f"Already listed: `{app_id}` `{version}` on `{env_name}` `{channel}` at `{head_sha[:12]}`."
                    )
                    set_output("should_publish", "false")
                    offer_profile(manifest_path)
                    if qualify:
                        set_output("qualify_existing", "true")
                    return
                write_summary(
                    f"Proceeding with publish: `{app_id}` `{version}` is listed on `{env_name}` `{channel}` "
                    f"at `{head_sha[:12]}` without an uploaded S3 tarball."
                )
            else:
                write_summary(
                    f"Skipped publish: `{app_id}` `{version}` is already listed on `{env_name}` `{channel}` "
                    f"at `{listed_sha[:12]}`; bump `version` in `lastdb-app.json` to publish `{head_sha[:12]}`."
                )
                set_output("should_publish", "false")
                offer_profile(manifest_path)
                return

    set_output("should_publish", "true")


def validate_qualification(channel: str) -> None:
    manifest, _, _ = load_manifest()
    if channel != "next" or json.loads(manifest.read_text(encoding="utf-8")).get("audience") != "private":
        raise SystemExit(f"{CALLER}: private qualification requires a private manifest and the next channel")


def mode_qualify_existing() -> None:
    channel = os.environ.get("PUBLISH_CHANNEL", "next").strip()
    validate_qualification(channel)
    _, app_id, version = load_manifest()
    sha = os.environ["EXPECTED_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise SystemExit(f"{CALLER}: invalid expected commit")
    env_name, api_key, scoped_app = decode_publish_key(os.environ.get("LASTDB_PUBLISH_KEY", ""), CALLER)
    if env_name != "prod":
        raise SystemExit(f"{CALLER}: private next qualification requires a production registry key")
    if scoped_app is not None and scoped_app != app_id:
        raise SystemExit(f"{CALLER}: publish key is scoped to a different app")
    owned = fetch_owned(resolve_registry_api_url(env_name, CALLER), app_id, api_key, CALLER, "edgevector-app-publish")
    if owned is None or not any(
        row.get("channel") == channel and row.get("status") == "listed"
        and row.get("app_version") == version and str(row.get("sha", "")).lower() == sha
        for row in owned.get("interfaces", [])
    ) or not any(str(row.get("sha", "")).lower() == sha for row in owned.get("tarballs", [])):
        raise SystemExit(f"{CALLER}: the exact listed release and tarball are unavailable for qualification")
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    with tempfile.TemporaryDirectory(prefix="ldb-qualify-list-", dir=scratch_parent) as temporary:
        apps_root = Path(temporary)
        save_existing_private_list(apps_root, env_name, app_id, owned.get("metadata") or {})
        qualify_private(os.environ.get("LASTDB_BIN", "lastdb"), apps_root, app_id, version, sha)
    write_summary(f"Qualified signed private `{app_id}` `{version}` on `{channel}` at `{sha}`.")


def mode_publish() -> None:
    channel = os.environ.get("PUBLISH_CHANNEL", "next").strip()
    if channel not in ("next", "stable"):
        raise SystemExit(f"{CALLER}: channel must be next or stable")
    qualify = parse_bool("QUALIFY_PRIVATE_NEXT", False, CALLER)
    if qualify:
        validate_qualification(channel)
    manifest_path, app_id, version = load_manifest()
    head_sha = git_output("rev-parse", "HEAD")
    raw_token = os.environ.get("LASTDB_PUBLISH_KEY", "")
    env_name, _, _ = decode_publish_key(raw_token, CALLER)
    if qualify and env_name != "prod":
        raise SystemExit(f"{CALLER}: private next qualification requires a production registry key")
    registry_api_url = resolve_registry_api_url(env_name, CALLER)
    lastdb_bin = os.environ.get("LASTDB_BIN", "lastdb")
    lastdb_tag = os.environ.get("LASTDB_TAG", "unknown")

    ensure_canonical_origin()
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    scratch = Path(tempfile.mkdtemp(prefix="ldb-app-publish-", dir=scratch_parent)).resolve()
    empty_home = scratch / "home"
    apps_root = scratch / "apps"
    empty_home.mkdir(mode=0o700)
    apps_root.mkdir(mode=0o700)
    try:
        env = cli_env(raw_token, env_name, registry_api_url, apps_root)
        proc = subprocess.run(
            [
                lastdb_bin,
                "--data-dir",
                str(empty_home),
                "app",
                "publish",
                "--manifest",
                str(manifest_path),
                "--channel",
                channel,
                "--json",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.stderr.strip() and not qualify:
            print(redact(proc.stderr.strip()), file=sys.stderr, flush=True)
        if proc.returncode != 0:
            if not qualify and not proc.stderr.strip() and proc.stdout.strip():
                print(redact(proc.stdout.strip()), file=sys.stderr, flush=True)
            raise SystemExit(f"{CALLER}: lastdb app publish exited {proc.returncode}")
        try:
            reply = decode_json("AppPublishJson", proc.stdout, CALLER)
        except SystemExit:
            if qualify:
                raise SystemExit(f"{CALLER}: private publish response failed contract validation") from None
            raise
        if reply["status"] != "listed":
            raise SystemExit(f"{CALLER}: AppPublishJson status is {reply['status']!r}, expected 'listed'")
        if qualify:
            if reply.get("audience") != "private":
                raise SystemExit(f"{CALLER}: expected a private publication")
            qualify_private(lastdb_bin, apps_root, app_id, version, head_sha)
            write_summary(f"Qualified signed private `{app_id}` `{version}` on `{channel}` at `{head_sha}`.")
        set_output("published", "true")
        write_summary(
            f"### Published `{app_id}` `{version}` to `{env_name}` `{channel}`\n\n"
            f"- Commit: `{head_sha}`\n"
            f"- Audience: `{reply.get('audience') or 'public'}`\n"
            f"- LastDB CLI: `{lastdb_tag}`\n"
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def mode_profile() -> None:
    """Send the app profile of the manifest with no release (`lastdb app publish --profile-only`).

    A profile that is not stored is a warning: it never blocks a release or its promotion.
    """
    manifest_path, app_id, _ = load_manifest()
    raw_token = os.environ.get("LASTDB_PUBLISH_KEY", "")
    env_name, _, _ = decode_publish_key(raw_token, CALLER)
    registry_api_url = resolve_registry_api_url(env_name, CALLER)
    lastdb_bin = os.environ.get("LASTDB_BIN", "lastdb")
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    with tempfile.TemporaryDirectory(prefix="ldb-app-profile-", dir=scratch_parent) as temporary:
        empty_home = Path(temporary).resolve() / "home"
        apps_root = Path(temporary).resolve() / "apps"
        empty_home.mkdir(mode=0o700)
        apps_root.mkdir(mode=0o700)
        try:
            proc = subprocess.run(
                [lastdb_bin, "--data-dir", str(empty_home), "app", "publish", "--manifest",
                 str(manifest_path), "--profile-only", "--json"],
                env=cli_env(raw_token, env_name, registry_api_url, apps_root),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
            )
            code, out, err = proc.returncode, proc.stdout, proc.stderr.strip()
        except subprocess.TimeoutExpired:
            code, out, err = 124, "", "lastdb app publish --profile-only timed out"
    if code != 0:
        detail = err or out.strip()
        if detail:
            print(redact(detail), file=sys.stderr, flush=True)
        print(f"::warning::{CALLER}: the app profile of {app_id} was not stored (exit {code})", flush=True)
        write_summary(f"The app profile of `{app_id}` was **not stored** on `{env_name}`; see the job log.")
        return
    reply = decode_json("AppPublishJson", out, CALLER)
    if reply["status"] != "stored":
        raise SystemExit(f"{CALLER}: AppPublishJson status is {reply['status']!r}, expected 'stored'")
    write_summary(
        f"Stored the app profile of `{app_id}` on `{env_name}`: display name, category, tags and skills "
        "from `lastdb-app.json`."
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("check", "publish", "qualify-existing", "profile"), required=True)
    args = parser.parse_args()
    if args.mode == "check":
        mode_check()
    elif args.mode == "publish":
        mode_publish()
    elif args.mode == "profile":
        mode_profile()
    else:
        mode_qualify_existing()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
