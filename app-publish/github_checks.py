#!/usr/bin/env python3
"""Shared CI helpers for app-publish and app-promote-stable (zero-REST checks)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lastdb_contract import decode  # noqa: E402

PROD_REGISTRY_API_URL = "https://t37yopm41e.execute-api.us-east-1.amazonaws.com"
VALID_ENVIRONMENTS = ("dev", "prod")
PUBLISH_KEY_PREFIX = "lastdb_pub_v1_"
PRIVATE_PREFIX_RE = re.compile(r"/private/[0-9a-f]{32}", re.IGNORECASE)
SHA40_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)

MAIN_TIP_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        oid
      }
    }
  }
}
""".strip()

CHECK_RUNS_QUERY = """
query($owner: String!, $name: String!, $sha: String!, $check: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $sha) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100) {
            nodes {
              ... on CheckRun { name conclusion }
              ... on StatusContext { context state }
            }
          }
        }
        checkSuites(last: 25) {
          nodes {
            checkRuns(first: 50, filterBy: { checkName: $check }) {
              nodes { name conclusion }
            }
          }
        }
      }
    }
  }
}
""".strip()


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


def parse_bool(name: str, default: bool, caller: str) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    raise SystemExit(f"{caller}: {name} must be true or false")


def git_output(*args: str, cwd: Path | None = None) -> str:
    return subprocess.check_output(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        timeout=30,
    ).strip()


def ensure_canonical_origin() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        return
    canonical = f"https://github.com/{repo}.git"
    current = git_output("remote", "get-url", "origin")
    if current != canonical:
        subprocess.run(["git", "remote", "set-url", "origin", canonical], check=True, timeout=30)


def validate_https_url(url: str, source: str, caller: str) -> str:
    trimmed = url.strip().rstrip("/")
    if not trimmed.startswith("https://") or len(trimmed) <= len("https://"):
        raise SystemExit(f"{caller}: {source} must be an https:// URL")
    return trimmed


def dev_environments_raw() -> str:
    return (
        os.environ.get("LASTDB_DEV_ENVIRONMENTS_JSON")
        or os.environ.get("INPUT_DEV_ENVIRONMENTS_JSON")
        or ""
    ).strip()


def read_dev_env_field(field_name: str, caller: str) -> str | None:
    raw_json = dev_environments_raw()
    if not raw_json:
        return None
    try:
        payload = json.loads(raw_json)
    except ValueError:
        raise SystemExit(f"{caller}: LASTDB_DEV_ENVIRONMENTS_JSON is not valid JSON") from None
    if not isinstance(payload, dict):
        raise SystemExit(f"{caller}: LASTDB_DEV_ENVIRONMENTS_JSON must be a JSON object")
    if "environments" in payload:
        envs = payload.get("environments")
        entry = envs.get("dev") if isinstance(envs, dict) else None
    else:
        entry = payload
    if not isinstance(entry, dict):
        raise SystemExit(f"{caller}: LASTDB_DEV_ENVIRONMENTS_JSON is missing dev entry for {field_name}")
    value = entry.get(field_name)
    return value.strip() if isinstance(value, str) and value.strip() else None


def resolve_dev_url(field_name: str, override_env: str, caller: str) -> str:
    override = os.environ.get(override_env, "").strip()
    if override:
        return validate_https_url(override, override_env, caller)
    if not dev_environments_raw():
        raise SystemExit(
            f"{caller}: dev {field_name} is not configured; set LASTDB_DEV_ENVIRONMENTS_JSON or {override_env}"
        )
    value = read_dev_env_field(field_name, caller)
    if not value:
        raise SystemExit(
            f"{caller}: LASTDB_DEV_ENVIRONMENTS_JSON is missing non-empty dev {field_name}"
        )
    return validate_https_url(value, f"LASTDB_DEV_ENVIRONMENTS_JSON dev {field_name}", caller)


def resolve_registry_api_url(env_name: str, caller: str) -> str:
    if env_name == "prod":
        return PROD_REGISTRY_API_URL
    if env_name == "dev":
        return resolve_dev_url("registry_api", "LASTDB_REGISTRY_API_URL", caller)
    raise SystemExit(f"{caller}: unsupported environment '{env_name}'")


def decode_publish_key(raw: str, caller: str) -> tuple[str, str, str | None]:
    trimmed = raw.strip()
    if not trimmed:
        raise SystemExit(f"{caller}: LASTDB_PUBLISH_KEY secret is not configured for this repository")
    if not trimmed.startswith(PUBLISH_KEY_PREFIX):
        raise SystemExit(f"{caller}: LASTDB_PUBLISH_KEY must start with 'lastdb_pub_v1_'")
    encoded = trimmed[len(PUBLISH_KEY_PREFIX):]
    padded = encoded + ("=" * ((4 - len(encoded) % 4) % 4))
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, UnicodeDecodeError):
        raise SystemExit(f"{caller}: LASTDB_PUBLISH_KEY payload is malformed") from None
    env_name = payload.get("env")
    api_key = payload.get("api_key", "")
    scoped_app = payload.get("app_id")
    if env_name not in VALID_ENVIRONMENTS or not isinstance(api_key, str) or not api_key.startswith(("ldc_", "em_")):
        raise SystemExit(f"{caller}: LASTDB_PUBLISH_KEY has invalid environment or API key")
    return env_name, api_key, scoped_app if isinstance(scoped_app, str) else None


def _split_repo(repo: str, caller: str) -> tuple[str, str]:
    owner, sep, name = repo.strip().partition("/")
    if not sep or not owner or not name or "/" in name:
        raise SystemExit(f"{caller}: invalid GITHUB_REPOSITORY '{repo}'")
    return owner, name


def _run_gh_graphql(query: str, variables: dict[str, str], caller: str) -> dict:
    cmd = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        cmd.extend(["-f", f"{key}={value}"])
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise SystemExit(f"{caller}: GitHub GraphQL query failed: {detail}")
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        raise SystemExit(f"{caller}: GitHub GraphQL returned invalid JSON") from None
    if not isinstance(payload, dict) or payload.get("errors"):
        raise SystemExit(f"{caller}: GitHub GraphQL query returned errors: {payload.get('errors')}")
    return payload


def _ls_remote_main_tip() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "origin", "refs/heads/main"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "refs/heads/main" and SHA40_RE.fullmatch(parts[0]):
            return parts[0].lower()
    return None


def require_main_tip(repo: str, head_sha: str, caller: str, skip_label: str) -> bool:
    latest = _ls_remote_main_tip()
    if latest is None:
        owner, name = _split_repo(repo, caller)
        payload = _run_gh_graphql(MAIN_TIP_QUERY, {"owner": owner, "name": name}, caller)
        oid = (
            (((payload.get("data") or {}).get("repository") or {}).get("defaultBranchRef") or {})
            .get("target") or {}
        ).get("oid")
        if not isinstance(oid, str) or not SHA40_RE.fullmatch(oid):
            raise SystemExit(f"{caller}: GitHub GraphQL main tip query returned invalid OID")
        latest = oid.lower()
    if latest != head_sha.lower():
        write_summary(
            f"Skipped {skip_label}: superseded commit `{head_sha[:12]}` (`main` is now `{latest[:12]}`)."
        )
        return False
    return True


def _check_succeeded_in_commit(commit_obj: dict, check_name: str) -> bool:
    rollup = ((commit_obj.get("statusCheckRollup") or {}).get("contexts") or {}).get("nodes") or []
    for node in rollup:
        if not isinstance(node, dict):
            continue
        if node.get("name") == check_name and str(node.get("conclusion") or "").upper() == "SUCCESS":
            return True
        if node.get("context") == check_name and str(node.get("state") or "").upper() == "SUCCESS":
            return True
    suites = (commit_obj.get("checkSuites") or {}).get("nodes") or []
    for suite in suites:
        if not isinstance(suite, dict):
            continue
        for run in (suite.get("checkRuns") or {}).get("nodes") or []:
            if (
                isinstance(run, dict)
                and run.get("name") == check_name
                and str(run.get("conclusion") or "").upper() == "SUCCESS"
            ):
                return True
    return False


def require_check_success(repo: str, head_sha: str, check_name: str, caller: str) -> None:
    owner, name = _split_repo(repo, caller)
    payload = _run_gh_graphql(
        CHECK_RUNS_QUERY,
        {"owner": owner, "name": name, "sha": head_sha, "check": check_name},
        caller,
    )
    commit_obj = ((payload.get("data") or {}).get("repository") or {}).get("object")
    if isinstance(commit_obj, dict) and _check_succeeded_in_commit(commit_obj, check_name):
        return
    raise SystemExit(
        f"{caller}: required check '{check_name}' has not succeeded on commit {head_sha}"
    )


def fetch_owned(
    registry_api_url: str,
    app_id: str,
    api_key: str,
    caller: str,
    user_agent: str,
) -> dict | None:
    url = f"{registry_api_url}/v1/apps/{app_id}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": user_agent},
        method="GET",
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise SystemExit(f"{caller}: registry owner response exceeded size bound")
            data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SystemExit(f"{caller}: registry owner read for '{app_id}' failed with HTTP {exc.code}") from None
    try:
        return decode("OwnerAppResponse", data, caller)
    except SystemExit:
        # Validation diagnostics can contain the private prefix from metadata.
        raise SystemExit(f"{caller}: registry owner response failed contract validation") from None


def fetch_owned_state(
    registry_api_url: str,
    app_id: str,
    api_key: str,
    caller: str,
    user_agent: str,
) -> tuple[list[dict], set[str] | None]:
    owned = fetch_owned(registry_api_url, app_id, api_key, caller, user_agent)
    if owned is None:
        return [], None
    interfaces = list(owned.get("interfaces") or [])
    if "tarballs" not in owned:
        return interfaces, None
    return interfaces, {str(item["sha"]).lower() for item in owned.get("tarballs") or [] if item.get("sha")}
