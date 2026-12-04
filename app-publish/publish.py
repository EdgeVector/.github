#!/usr/bin/env python3
"""Daemon-free CI app publishing via a delegated LASTDB_PUBLISH_KEY token."""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REGISTRY_API_URLS = {
    "dev": "https://kn2b53tt1c.execute-api.us-east-1.amazonaws.com",
    "prod": "https://t37yopm41e.execute-api.us-east-1.amazonaws.com",
}
PUBLISH_KEY_PREFIX = "lastdb_pub_v1_"
PRIVATE_PREFIX_RE = re.compile(r"/private/[0-9a-f]{32}", re.IGNORECASE)
STRIP_ENV_KEYS = (
    "LASTDB_HOME",
    "LASTDB_SOCKET",
    "LASTDB_SOCKET_PATH",
    "LASTDB_PUBLISH_KEY",
    "EXEMEM_DEV_API_KEY",
    "LASTDB_ENV",
    "ENVIRONMENT",
    "EXEMEM_ENV",
    "EXEMEM_API_URL",
    "LASTDB_APPS_ROOT",
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def redact(text: str) -> str:
    return PRIVATE_PREFIX_RE.sub("/private/[redacted]", text)


def write_summary(line: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    print(line, flush=True)


def set_output(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")


def parse_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    raise SystemExit(f"app-publish: {name} must be true or false")


def load_manifest() -> tuple[Path, str, str]:
    manifest_path = Path(os.environ.get("PUBLISH_MANIFEST", "lastdb-app.json")).resolve(strict=True)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    app_id = data.get("app_id", "")
    version = data.get("version", "")
    if not isinstance(app_id, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", app_id):
        raise SystemExit("app-publish: manifest has missing or invalid app_id")
    if not isinstance(version, str) or not version.strip() or version.strip() != version:
        raise SystemExit("app-publish: manifest has missing or invalid version")
    return manifest_path, app_id, version


def decode_publish_key(raw: str) -> tuple[str, str, str | None]:
    trimmed = raw.strip()
    if not trimmed:
        raise SystemExit(
            "app-publish: LASTDB_PUBLISH_KEY secret is not configured for this repository"
        )
    if not trimmed.startswith(PUBLISH_KEY_PREFIX):
        raise SystemExit("app-publish: LASTDB_PUBLISH_KEY must start with 'lastdb_pub_v1_'")
    encoded = trimmed[len(PUBLISH_KEY_PREFIX):]
    padded = encoded + ("=" * ((4 - len(encoded) % 4) % 4))
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, UnicodeDecodeError):
        raise SystemExit("app-publish: LASTDB_PUBLISH_KEY payload is malformed") from None
    env_name = payload.get("env")
    api_key = payload.get("api_key", "")
    scoped_app = payload.get("app_id")
    if env_name not in REGISTRY_API_URLS or not isinstance(api_key, str) or not api_key.startswith("em_"):
        raise SystemExit("app-publish: LASTDB_PUBLISH_KEY has invalid environment or API key")
    # Defense-in-depth masking for embedded API key in GitHub Actions logs.
    print(f"::add-mask::{api_key}", flush=True)
    return env_name, api_key, scoped_app if isinstance(scoped_app, str) else None


def git_output(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, timeout=30).strip()


def require_main_tip(repo: str, head_sha: str) -> bool:
    latest = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/commits/main", "--jq", ".sha"],
        text=True,
        timeout=30,
    ).strip()
    if latest != head_sha:
        write_summary(
            f"Skipped publish: superseded commit `{head_sha[:12]}` (`main` is now `{latest[:12]}`)."
        )
        return False
    return True


def require_check_success(repo: str, head_sha: str, check_name: str) -> None:
    raw = subprocess.check_output(
        [
            "gh", "api", "--paginate",
            f"repos/{repo}/commits/{head_sha}/check-runs?per_page=100",
            "--jq", ".check_runs[] | {name, conclusion}",
        ],
        text=True,
        timeout=30,
    )
    ok = False
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get("name") == check_name and item.get("conclusion") == "success":
            ok = True
            break
    if not ok:
        raise SystemExit(
            f"app-publish: required check '{check_name}' has not succeeded on commit {head_sha}"
        )


def fetch_owned_interfaces(env_name: str, app_id: str, api_key: str) -> list[dict]:
    url = f"{REGISTRY_API_URLS[env_name]}/v1/apps/{app_id}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "edgevector-app-publish",
        },
        method="GET",
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise SystemExit("app-publish: registry owner response exceeded size bound")
            data = json.loads(raw)
            interfaces = data.get("interfaces")
            return interfaces if isinstance(interfaces, list) else []
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise SystemExit(
            f"app-publish: registry owner read for '{app_id}' failed with HTTP {exc.code}"
        ) from None


def mode_check() -> None:
    channel = os.environ.get("PUBLISH_CHANNEL", "next").strip()
    if channel not in ("next", "stable"):
        raise SystemExit("app-publish: channel must be next or stable")
    _, app_id, version = load_manifest()
    head_sha = git_output("rev-parse", "HEAD")
    set_output("app_id", app_id)
    set_output("version", version)
    set_output("sha", head_sha)

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if parse_bool("REQUIRE_MAIN_TIP", True):
        if not repo:
            raise SystemExit("app-publish: GITHUB_REPOSITORY is required for require-main-tip")
        if not require_main_tip(repo, head_sha):
            set_output("should_publish", "false")
            return

    check_name = os.environ.get("REQUIRE_CHECK_NAME", "").strip()
    if check_name:
        if not repo:
            raise SystemExit("app-publish: GITHUB_REPOSITORY is required for require-check-name")
        require_check_success(repo, head_sha, check_name)

    env_name, api_key, scoped_app = decode_publish_key(os.environ.get("LASTDB_PUBLISH_KEY", ""))
    if scoped_app is not None and scoped_app != app_id:
        raise SystemExit(
            f"app-publish: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'"
        )

    if parse_bool("SKIP_IF_UNCHANGED", True):
        interfaces = fetch_owned_interfaces(env_name, app_id, api_key)
        matching = [
            row for row in interfaces
            if row.get("channel") == channel and row.get("status") == "listed"
        ]
        same_ver = next((row for row in matching if row.get("app_version") == version), None)
        if same_ver is not None:
            listed_sha = str(same_ver.get("sha") or "")
            if listed_sha == head_sha:
                write_summary(
                    f"Already listed: `{app_id}` `{version}` on `{env_name}` `{channel}` at `{head_sha[:12]}`."
                )
            else:
                write_summary(
                    f"Skipped publish: `{app_id}` `{version}` is already listed on `{env_name}` `{channel}` "
                    f"at `{listed_sha[:12]}`; bump `version` in `lastdb-app.json` to publish `{head_sha[:12]}`."
                )
            set_output("should_publish", "false")
            return

    set_output("should_publish", "true")


def ensure_canonical_origin() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        return
    canonical = f"https://github.com/{repo}.git"
    current = git_output("remote", "get-url", "origin")
    if current != canonical:
        subprocess.run(["git", "remote", "set-url", "origin", canonical], check=True, timeout=30)


def mode_publish() -> None:
    channel = os.environ.get("PUBLISH_CHANNEL", "next").strip()
    if channel not in ("next", "stable"):
        raise SystemExit("app-publish: channel must be next or stable")
    manifest_path, app_id, version = load_manifest()
    head_sha = git_output("rev-parse", "HEAD")
    raw_token = os.environ.get("LASTDB_PUBLISH_KEY", "")
    env_name, _, _ = decode_publish_key(raw_token)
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
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV_KEYS}
        env["LASTDB_PUBLISH_KEY"] = raw_token
        env["LASTDB_APPS_ROOT"] = str(apps_root)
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
        if proc.stderr.strip():
            print(redact(proc.stderr.strip()), file=sys.stderr, flush=True)
        if proc.returncode != 0:
            if not proc.stderr.strip() and proc.stdout.strip():
                print(redact(proc.stdout.strip()), file=sys.stderr, flush=True)
            raise SystemExit(
                f"app-publish: lastdb app publish exited {proc.returncode}"
            )
        reply = json.loads(proc.stdout)
        if (
            reply.get("status") != "listed"
            or reply.get("app_id") != app_id
            or reply.get("channel") != channel
        ):
            raise SystemExit("app-publish: registry reply did not confirm listed publication")
        api_version = reply.get("api_version")
        audience = reply.get("audience", "public")
        set_output("published", "true")
        write_summary(
            f"### Published `{app_id}` `{version}` to `{env_name}` `{channel}`\n\n"
            f"- Commit: `{head_sha}`\n"
            f"- App API version: `{api_version}`\n"
            f"- Audience: `{audience}`\n"
            f"- LastDB CLI: `{lastdb_tag}`\n"
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("check", "publish"), required=True)
    args = parser.parse_args()
    if args.mode == "check":
        mode_check()
    else:
        mode_publish()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
