#!/usr/bin/env python3
"""Qualify a next-listed app against Homebrew stable LastDB and promote to stable."""

from __future__ import annotations

import argparse
import base64
import importlib.util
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
    "prod": "https://t37yopm41e.execute-api.us-east-1.amazonaws.com",
}
PUBLIC_INDEX_URLS = {
    "prod": "https://lastdb-app-registry-prod-152335099025.s3.us-east-1.amazonaws.com/v1/lists",
}
VALID_ENVIRONMENTS = ("dev", "prod")
PUBLISH_KEY_PREFIX = "lastdb_pub_v1_"
PRIVATE_PREFIX_RE = re.compile(r"/private/[0-9a-f]{32}", re.IGNORECASE)
APP_ID_RE = re.compile(r"^[a-z0-9-]{1,40}$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
PARTIAL_RE = re.compile(
    r"^[v=]?(0|[1-9]\d*|x|X|\*)(?:\.(0|[1-9]\d*|x|X|\*)(?:\.(0|[1-9]\d*|x|X|\*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?)?)?$"
)
COMPARATOR_RE = re.compile(r"^(>=|<=|>|<|=|\^|~)?\s*(.+)$")
STRIP_ENV_KEYS = (
    "LASTDB_HOME",
    "LASTDB_SOCKET",
    "LASTDB_SOCKET_PATH",
    "LASTDB_PUBLISH_KEY",
    "EXEMEM_DEV_API_KEY",
    "LASTDB_CLOUD_API_KEY",
    "LASTDB_ENV",
    "ENVIRONMENT",
    "EXEMEM_ENV",
    "LASTDB_CLOUD_ENV",
    "EXEMEM_API_URL",
    "LASTDB_APPS_ROOT",
    "EDGEVECTOR_SOURCE_TOKEN",
    "EDGEVECTOR_APP_ID",
    "EDGEVECTOR_APP_PRIVATE_KEY",
    "INPUT_DEV_ENVIRONMENTS_JSON",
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
    raise SystemExit(f"app-promote-stable: {name} must be true or false")


def parse_semver(raw: str) -> tuple[int, int, int, tuple[int | str, ...]] | None:
    match = SEMVER_RE.fullmatch(raw.strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre_raw = match.group(4)
    if not pre_raw:
        return (major, minor, patch, ())
    pre = tuple(int(part) if part.isdigit() else part for part in pre_raw.split("."))
    return (major, minor, patch, pre)


def cmp_semver(
    left: tuple[int, int, int, tuple[int | str, ...]],
    right: tuple[int, int, int, tuple[int | str, ...]],
) -> int:
    if left[:3] != right[:3]:
        return -1 if left[:3] < right[:3] else 1
    lpre, rpre = left[3], right[3]
    if not lpre and not rpre:
        return 0
    if not lpre:
        return 1
    if not rpre:
        return -1
    for lpart, rpart in zip(lpre, rpre):
        if lpart == rpart:
            continue
        if isinstance(lpart, int) and isinstance(rpart, int):
            return -1 if lpart < rpart else 1
        if isinstance(lpart, int):
            return -1
        if isinstance(rpart, int):
            return 1
        return -1 if lpart < rpart else 1
    if len(lpre) == len(rpre):
        return 0
    return -1 if len(lpre) < len(rpre) else 1


def parse_partial(token: str) -> tuple[int | None, int | None, int | None, tuple[int | str, ...]]:
    match = PARTIAL_RE.fullmatch(token.strip())
    if not match:
        raise ValueError(f"unsupported SemVer comparator token: {token!r}")
    parts: list[int | None] = []
    for grp in match.groups()[:3]:
        if grp is None or grp in ("*", "x", "X"):
            parts.append(None)
        else:
            parts.append(int(grp))
    pre_raw = match.group(4)
    pre = tuple(int(p) if p.isdigit() else p for p in pre_raw.split(".")) if pre_raw else ()
    return parts[0], parts[1], parts[2], pre


def expand_comparator(token: str) -> list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]]:
    if token in ("*", "x", "X"):
        return [(">=", (0, 0, 0, ()))]
    match = COMPARATOR_RE.fullmatch(token.strip())
    if not match:
        raise ValueError(f"unsupported SemVer comparator: {token!r}")
    op = match.group(1) or "="
    major, minor, patch, pre = parse_partial(match.group(2))

    if major is None:
        return [(">=", (0, 0, 0, ()))]

    if op == "^":
        low = (major, minor or 0, patch or 0, pre)
        if major > 0:
            high = (major + 1, 0, 0, (0,))
        elif minor is None:
            high = (1, 0, 0, (0,))
        elif minor > 0:
            high = (0, minor + 1, 0, (0,))
        elif patch is None:
            high = (0, 1, 0, (0,))
        else:
            high = (0, 0, patch + 1, (0,))
        return [(">=", low), ("<", high)]

    if op == "~":
        low = (major, minor or 0, patch or 0, pre)
        if minor is None:
            high = (major + 1, 0, 0, (0,))
        else:
            high = (major, minor + 1, 0, (0,))
        return [(">=", low), ("<", high)]

    if op == "=":
        if minor is None:
            return [(">=", (major, 0, 0, ())), ("<", (major + 1, 0, 0, (0,)))]
        if patch is None:
            return [(">=", (major, minor, 0, ())), ("<", (major, minor + 1, 0, (0,)))]
        return [("=", (major, minor, patch, pre))]

    if op == ">=":
        return [(">=", (major, minor or 0, patch or 0, pre))]

    if op == "<":
        return [("<", (major, minor or 0, patch or 0, pre))]

    if op == "<=":
        if minor is None:
            return [("<", (major + 1, 0, 0, (0,)))]
        if patch is None:
            return [("<", (major, minor + 1, 0, (0,)))]
        return [("<=", (major, minor, patch, pre))]

    if op == ">":
        if minor is None:
            return [(">=", (major + 1, 0, 0, ()))]
        if patch is None:
            return [(">=", (major, minor + 1, 0, ()))]
        return [(">", (major, minor, patch, pre))]

    raise ValueError(f"unsupported SemVer operator: {op!r}")


def parse_clause(clause: str) -> list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]]:
    text = clause.strip()
    if not text or text in ("*", "x", "X"):
        return [(">=", (0, 0, 0, ()))]
    hyphen = re.split(r"\s+-\s+", text)
    if len(hyphen) == 2:
        left_raw, right_raw = hyphen
        return expand_comparator(f">={left_raw.strip()}") + expand_comparator(f"<={right_raw.strip()}")
    if len(hyphen) > 2:
        raise ValueError(f"malformed SemVer hyphen range: {clause!r}")
    normalized = re.sub(r"(>=|<=|>|<|=|\^|~)\s+", r"\1", text)
    comparators: list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]] = []
    for token in normalized.split():
        comparators.extend(expand_comparator(token))
    return comparators


def semver_satisfies(version_str: str, spec_str: str) -> bool:
    cand = parse_semver(version_str)
    if cand is None:
        return False
    for clause in spec_str.split("||"):
        comparators = parse_clause(clause)
        if cand[3]:
            allowed_pre = any(bound[3] and bound[:3] == cand[:3] for _, bound in comparators)
            if not allowed_pre:
                continue
        matched = True
        for op, bound in comparators:
            diff = cmp_semver(cand, bound)
            if op == "=" and diff != 0:
                matched = False
                break
            if op == ">=" and diff < 0:
                matched = False
                break
            if op == ">" and diff <= 0:
                matched = False
                break
            if op == "<=" and diff > 0:
                matched = False
                break
            if op == "<" and diff >= 0:
                matched = False
                break
        if matched:
            return True
    return False


def git_output(*args: str, cwd: Path | None = None) -> str:
    return subprocess.check_output(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        timeout=30,
    ).strip()


def load_manifest_data(raw_text: str, label: str) -> tuple[str, str, str, dict[str, str]]:
    data = json.loads(raw_text)
    app_id = data.get("app_id", "")
    version = data.get("version", "")
    audience = data.get("audience") or "public"
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id):
        raise SystemExit(f"app-promote-stable: {label} has missing or invalid app_id")
    if not isinstance(version, str) or not version.strip() or version.strip() != version:
        raise SystemExit(f"app-promote-stable: {label} has missing or invalid version")
    if audience not in ("public", "private"):
        raise SystemExit(f"app-promote-stable: {label} has invalid audience '{audience}'")
    deps_raw = data.get("dependencies")
    deps: dict[str, str] = {}
    if isinstance(deps_raw, dict):
        for dep_id, spec in deps_raw.items():
            if not isinstance(dep_id, str) or not APP_ID_RE.fullmatch(dep_id) or not isinstance(spec, str):
                raise SystemExit(f"app-promote-stable: {label} has malformed dependencies entry")
            deps[dep_id] = spec
    elif deps_raw not in (None, []):
        raise SystemExit(f"app-promote-stable: {label} has malformed dependencies field")
    return app_id, version, audience, deps


def manifest_rel_path() -> str:
    raw = os.environ.get("PUBLISH_MANIFEST", "lastdb-app.json").strip() or "lastdb-app.json"
    repo_root = Path(git_output("rev-parse", "--show-toplevel")).resolve(strict=True)
    manifest_abs = Path(raw).resolve(strict=True)
    try:
        return manifest_abs.relative_to(repo_root).as_posix()
    except ValueError:
        raise SystemExit("app-promote-stable: manifest path must be inside the repository") from None


def _validate_https_url(url: str, source: str) -> str:
    trimmed = url.strip().rstrip("/")
    if not trimmed.startswith("https://") or len(trimmed) <= len("https://"):
        raise SystemExit(f"app-promote-stable: {source} must be an https:// URL")
    return trimmed


def _dev_environments_raw() -> str:
    return (
        os.environ.get("LASTDB_DEV_ENVIRONMENTS_JSON")
        or os.environ.get("INPUT_DEV_ENVIRONMENTS_JSON")
        or ""
    ).strip()


def resolve_dev_url(field_name: str, override_env: str) -> str:
    override = os.environ.get(override_env, "").strip()
    if override:
        return _validate_https_url(override, override_env)
    raw_json = _dev_environments_raw()
    if not raw_json:
        raise SystemExit(
            f"app-promote-stable: dev {field_name} is not configured; set LASTDB_DEV_ENVIRONMENTS_JSON or {override_env}"
        )
    try:
        payload = json.loads(raw_json)
    except ValueError:
        raise SystemExit(
            "app-promote-stable: LASTDB_DEV_ENVIRONMENTS_JSON is not valid JSON"
        ) from None
    if not isinstance(payload, dict):
        raise SystemExit(
            "app-promote-stable: LASTDB_DEV_ENVIRONMENTS_JSON must be a JSON object"
        )
    if "environments" in payload:
        envs = payload.get("environments")
        entry = envs.get("dev") if isinstance(envs, dict) else None
    else:
        entry = payload
    if not isinstance(entry, dict):
        raise SystemExit(
            f"app-promote-stable: LASTDB_DEV_ENVIRONMENTS_JSON is missing dev entry for {field_name}"
        )
    value = entry.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise SystemExit(
            f"app-promote-stable: LASTDB_DEV_ENVIRONMENTS_JSON is missing non-empty dev {field_name}"
        )
    return _validate_https_url(value, f"LASTDB_DEV_ENVIRONMENTS_JSON dev {field_name}")


def resolve_registry_api_url(env_name: str) -> str:
    if env_name == "prod":
        return REGISTRY_API_URLS["prod"]
    if env_name == "dev":
        return resolve_dev_url("registry_api", "LASTDB_REGISTRY_API_URL")
    raise SystemExit(f"app-promote-stable: unsupported environment '{env_name}'")


def resolve_registry_index_url(env_name: str) -> str:
    if env_name == "prod":
        return PUBLIC_INDEX_URLS["prod"]
    if env_name == "dev":
        return resolve_dev_url("registry_index", "LASTDB_REGISTRY_INDEX_URL")
    raise SystemExit(f"app-promote-stable: unsupported environment '{env_name}'")


def decode_publish_key(raw: str) -> tuple[str, str, str | None]:
    trimmed = raw.strip()
    if not trimmed:
        raise SystemExit(
            "app-promote-stable: LASTDB_PUBLISH_KEY secret is not configured for this repository"
        )
    if not trimmed.startswith(PUBLISH_KEY_PREFIX):
        raise SystemExit("app-promote-stable: LASTDB_PUBLISH_KEY must start with 'lastdb_pub_v1_'")
    encoded = trimmed[len(PUBLISH_KEY_PREFIX):]
    padded = encoded + ("=" * ((4 - len(encoded) % 4) % 4))
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, UnicodeDecodeError):
        raise SystemExit("app-promote-stable: LASTDB_PUBLISH_KEY payload is malformed") from None
    env_name = payload.get("env")
    api_key = payload.get("api_key", "")
    scoped_app = payload.get("app_id")
    if env_name not in VALID_ENVIRONMENTS or not isinstance(api_key, str) or not api_key.startswith("em_"):
        raise SystemExit("app-promote-stable: LASTDB_PUBLISH_KEY has invalid environment or API key")
    return env_name, api_key, scoped_app if isinstance(scoped_app, str) else None


def require_main_tip(repo: str, head_sha: str) -> bool:
    latest = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/commits/main", "--jq", ".sha"],
        text=True,
        timeout=30,
    ).strip()
    if latest != head_sha:
        write_summary(
            f"Skipped stable promotion: superseded commit `{head_sha[:12]}` (`main` is now `{latest[:12]}`)."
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
    for line in raw.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get("name") == check_name and item.get("conclusion") == "success":
            return
    raise SystemExit(
        f"app-promote-stable: required check '{check_name}' has not succeeded on commit {head_sha}"
    )


def fetch_owned_interfaces(registry_api_url: str, app_id: str, api_key: str) -> list[dict]:
    url = f"{registry_api_url}/v1/apps/{app_id}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "edgevector-app-promote-stable",
        },
        method="GET",
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise SystemExit("app-promote-stable: registry owner response exceeded size bound")
            data = json.loads(raw)
            interfaces = data.get("interfaces")
            return interfaces if isinstance(interfaces, list) else []
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise SystemExit(
            f"app-promote-stable: registry owner read for '{app_id}' failed with HTTP {exc.code}"
        ) from None


def fetch_public_stable_versions(env_name: str) -> dict[str, list[str]]:
    url = f"{resolve_registry_index_url(env_name)}/stable/api/1/releases.signed.json"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "edgevector-app-promote-stable"},
        method="GET",
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise SystemExit("app-promote-stable: stable releases bundle exceeded size bound")
            bundle = json.loads(raw)
            payload_b64 = bundle.get("payload")
            if not isinstance(payload_b64, str):
                raise SystemExit("app-promote-stable: malformed releases.signed.json bundle")
            doc = json.loads(base64.b64decode(payload_b64))
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"app-promote-stable: failed to read {env_name} stable catalogue (HTTP {exc.code})"
        ) from None

    versions: dict[str, list[str]] = {}
    for entry in doc.get("releases", []) + doc.get("apps", []):
        if not isinstance(entry, dict) or entry.get("status") != "listed":
            continue
        dep_id = entry.get("app_id")
        ver = entry.get("app_version")
        if isinstance(dep_id, str) and isinstance(ver, str):
            bucket = versions.setdefault(dep_id, [])
            if ver not in bucket:
                bucket.append(ver)
    return versions


def verify_stable_dependencies(env_name: str, app_id: str, version: str, deps: dict[str, str]) -> None:
    if not deps:
        return
    stable_versions = fetch_public_stable_versions(env_name)
    missing: list[str] = []
    for dep_id, spec in sorted(deps.items()):
        available = stable_versions.get(dep_id, [])
        try:
            satisfied = any(semver_satisfies(ver, spec) for ver in available)
        except ValueError as exc:
            raise SystemExit(
                f"app-promote-stable: invalid dependency range for '{dep_id}' ({spec!r}): {exc}"
            ) from None
        if not satisfied:
            avail_text = ", ".join(sorted(available)) if available else "none"
            missing.append(f"`{dep_id}` (`{spec}`; {env_name} stable has: {avail_text})")
    if missing:
        detail = "; ".join(missing)
        write_summary(
            f"### Blocked stable promotion for `{app_id}` `{version}`\n\n"
            f"Declared dependencies are not yet satisfied on `{env_name}` `stable`: {detail}.\n"
            f"Promote the missing dependency app(s) to `{env_name}` `stable` first."
        )
        raise SystemExit(
            f"app-promote-stable: dependencies not satisfied on {env_name} stable: {detail}"
        )


def mode_check() -> None:
    rel = manifest_rel_path()
    head_manifest = Path(rel).read_text(encoding="utf-8")
    app_id, version, _, _ = load_manifest_data(head_manifest, rel)
    head_sha = git_output("rev-parse", "HEAD")
    set_output("app_id", app_id)
    set_output("version", version)
    set_output("target_sha", head_sha)

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if parse_bool("REQUIRE_MAIN_TIP", True):
        if not repo:
            raise SystemExit("app-promote-stable: GITHUB_REPOSITORY is required for require-main-tip")
        if not require_main_tip(repo, head_sha):
            set_output("should_promote", "false")
            return

    check_name = os.environ.get("REQUIRE_CHECK_NAME", "").strip()
    if check_name:
        if not repo:
            raise SystemExit("app-promote-stable: GITHUB_REPOSITORY is required for require-check-name")
        require_check_success(repo, head_sha, check_name)

    env_name, api_key, scoped_app = decode_publish_key(os.environ.get("LASTDB_PUBLISH_KEY", ""))
    if scoped_app is not None and scoped_app != app_id:
        raise SystemExit(
            f"app-promote-stable: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'"
        )
    registry_api_url = resolve_registry_api_url(env_name)

    interfaces = fetch_owned_interfaces(registry_api_url, app_id, api_key)
    if parse_bool("SKIP_IF_UNCHANGED", True):
        same_stable = next(
            (
                row for row in interfaces
                if row.get("channel") == "stable"
                and row.get("status") == "listed"
                and row.get("app_version") == version
            ),
            None,
        )
        if same_stable is not None:
            listed_sha = str(same_stable.get("sha") or "")
            if listed_sha == head_sha:
                write_summary(
                    f"Already listed: `{app_id}` `{version}` on `{env_name}` `stable` at `{head_sha[:12]}`."
                )
            else:
                write_summary(
                    f"Skipped stable promotion: `{app_id}` `{version}` is already listed on `{env_name}` `stable` "
                    f"at `{listed_sha[:12]}`; bump `version` in `lastdb-app.json` to publish `{head_sha[:12]}`."
                )
            set_output("should_promote", "false")
            return

    next_row = next(
        (
            row for row in interfaces
            if row.get("channel") == "next"
            and row.get("status") == "listed"
            and row.get("app_version") == version
        ),
        None,
    )
    if next_row is None:
        raise SystemExit(
            f"app-promote-stable: '{app_id}' '{version}' is not listed on '{env_name}' 'next'; "
            "publish to next before promoting to stable"
        )

    target_sha = str(next_row.get("sha") or "").strip()
    if not SHA40_RE.fullmatch(target_sha):
        raise SystemExit(f"app-promote-stable: next listing for '{app_id}' '{version}' has invalid sha")

    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", target_sha, head_sha],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if ancestor.returncode != 0:
        raise SystemExit(
            f"app-promote-stable: next-listed commit {target_sha} is not an ancestor of HEAD {head_sha} "
            "(ensure actions/checkout uses fetch-depth: 0)"
        )

    target_manifest_text = git_output("show", f"{target_sha}:{rel}")
    t_app_id, t_version, t_audience, t_deps = load_manifest_data(
        target_manifest_text, f"{target_sha[:12]}:{rel}"
    )
    if t_app_id != app_id or t_version != version:
        raise SystemExit(
            f"app-promote-stable: manifest at {target_sha[:12]} ({t_app_id} {t_version}) "
            f"does not match HEAD ({app_id} {version})"
        )
    if env_name == "dev" and t_audience != "private":
        resolve_registry_index_url(env_name)

    verify_stable_dependencies(env_name, app_id, version, t_deps)
    set_output("target_sha", target_sha)
    set_output("should_promote", "true")


def load_source_auth_helper():
    helper_path = Path(__file__).resolve().parent.parent / "edgevector-source-auth" / "mint_app_token.py"
    spec = importlib.util.spec_from_file_location("edgevector_mint_app_token", helper_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"app-promote-stable: missing source auth helper at {helper_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _strip_source_token_from_gh_env(env: dict[str, str], disallowed: set[str]) -> None:
    if not disallowed:
        return
    repo_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if repo_token in disallowed:
        repo_token = ""
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        if env.get(key, "").strip() in disallowed:
            env.pop(key, None)
    if "GH_TOKEN" not in env and repo_token:
        env["GH_TOKEN"] = repo_token


def clean_qual_env(lastdb_bin: str, env_name: str) -> dict[str, str]:
    raw_dev_json = _dev_environments_raw() if env_name == "dev" else ""
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV_KEYS}
    if env_name == "dev" and raw_dev_json and not env.get("LASTDB_DEV_ENVIRONMENTS_JSON", "").strip():
        env["LASTDB_DEV_ENVIRONMENTS_JSON"] = raw_dev_json
    explicit_source = os.environ.get("EDGEVECTOR_SOURCE_TOKEN", "").strip()
    if explicit_source:
        _strip_source_token_from_gh_env(env, {explicit_source})
    bin_dir = str(Path(lastdb_bin).resolve(strict=True).parent)
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", os.defpath)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def configure_edgevector_source_auth(env: dict[str, str], config_dir: Path) -> None:
    """Disable system credential helpers (e.g. macOS osxkeychain under isolated HOME)
    and configure zero-REST Git smart HTTP clones for private EdgeVector dependencies."""
    raw_app_id = (env.pop("EDGEVECTOR_APP_ID", "") or os.environ.get("EDGEVECTOR_APP_ID", "")).strip()
    raw_app_key = (
        env.pop("EDGEVECTOR_APP_PRIVATE_KEY", "") or os.environ.get("EDGEVECTOR_APP_PRIVATE_KEY", "")
    ).strip()
    explicit_source = (
        env.pop("EDGEVECTOR_SOURCE_TOKEN", "") or os.environ.get("EDGEVECTOR_SOURCE_TOKEN", "")
    ).strip()
    fallback_gh = env.get("GH_TOKEN", "").strip()
    helper = load_source_auth_helper()
    try:
        token, auth_mode = helper.resolve_source_auth(
            app_id=raw_app_id,
            app_private_key=raw_app_key,
            source_token=explicit_source,
            fallback_token=fallback_gh,
            caller="app-promote-stable",
        )
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None

    config_path = helper.write_edgevector_gitconfig(config_dir / "gitconfig", token)
    env["GIT_CONFIG_GLOBAL"] = str(config_path)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    disallowed = {t for t in (explicit_source, token if auth_mode == "github-app" else "") if t}
    _strip_source_token_from_gh_env(env, disallowed)


def resolve_rust_sysroot_bin(env: dict[str, str]) -> str | None:
    """Resolve real rustc/cargo toolchain bin dir before HOME is isolated, because
    lastdb app install clears RUSTUP_HOME when running prepare steps."""
    try:
        out = subprocess.check_output(
            ["rustc", "--print", "sysroot"],
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    cand = Path(out) / "bin" if out else None
    return str(cand) if cand and cand.is_dir() else None


def qualify_public(lastdb_bin: str, env_name: str, app_id: str, target_sha: str) -> str:
    registry_index_url = resolve_registry_index_url(env_name)
    env = clean_qual_env(lastdb_bin, env_name)
    if (
        env_name == "dev"
        and os.environ.get("LASTDB_REGISTRY_INDEX_URL", "").strip()
        and not env.get("LASTDB_REGISTRY_INDEX", "").strip()
    ):
        env["LASTDB_REGISTRY_INDEX"] = registry_index_url
    # Keep Unix socket paths well under macOS 104-byte sun_path limit.
    session_dir = Path(tempfile.mkdtemp(prefix="ldb-q-", dir="/tmp")).resolve()
    os.chmod(session_dir, 0o700)
    qual_home = session_dir / "home"
    qual_bin = qual_home / ".local" / "bin"
    qual_bin.mkdir(parents=True, mode=0o700)
    (qual_bin / "lastdb").symlink_to(Path(lastdb_bin).resolve(strict=True))
    real_home = Path.home()
    for var_name, rel_dir in (
        ("RUSTUP_HOME", ".rustup"),
        ("CARGO_HOME", ".cargo"),
        ("BUN_INSTALL", ".bun"),
    ):
        if var_name not in env and (real_home / rel_dir).is_dir():
            env[var_name] = str(real_home / rel_dir)
    rust_sysroot_bin = resolve_rust_sysroot_bin(env)
    env["HOME"] = str(qual_home)
    extra_path = [str(qual_bin)]
    if rust_sysroot_bin:
        extra_path.append(rust_sysroot_bin)
    env["PATH"] = os.pathsep.join(extra_path) + os.pathsep + env.get("PATH", os.defpath)
    configure_edgevector_source_auth(env, session_dir)
    try:
        up = subprocess.run(
            [lastdb_bin, "dev", "--session", "promote", "up", "--json"],
            cwd=str(session_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if up.stderr.strip():
            print(redact(up.stderr.strip()), file=sys.stderr, flush=True)
        if up.returncode != 0:
            raise SystemExit(f"app-promote-stable: Homebrew stable lastdb dev up exited {up.returncode}")
        up_data = json.loads(up.stdout)
        nodes = up_data.get("nodes") or []
        owner = next((n for n in nodes if n.get("name") == "owner"), None)
        if not owner or not owner.get("ready"):
            raise SystemExit("app-promote-stable: Homebrew stable owner dev node is not ready")
        daemon_build = str(owner.get("build") or "")
        if "nightly" in daemon_build.lower():
            raise SystemExit(f"app-promote-stable: expected stable daemon build, got '{daemon_build}'")

        install_cmd = [
            lastdb_bin, "dev", "--session", "promote", "exec", "owner", "--",
            lastdb_bin, "app", "install", app_id,
            "--env", env_name, "--channel", "next",
            "--accept-install", "--json",
        ]
        install_proc = subprocess.run(
            install_cmd,
            cwd=str(session_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if install_proc.stderr.strip():
            print(redact(install_proc.stderr.strip()), file=sys.stderr, flush=True)
        if install_proc.returncode != 0:
            pending: dict = {}
            try:
                parsed = json.loads(install_proc.stdout)
                if isinstance(parsed, dict):
                    pending = parsed
            except ValueError:
                pass
            plan_hash = pending.get("accept_dependency_plan")
            if isinstance(plan_hash, str) and SHA64_RE.fullmatch(plan_hash):
                changes = (pending.get("plan") or {}).get("changes") or []
                for change in changes:
                    if not isinstance(change, dict):
                        raise SystemExit("app-promote-stable: malformed dependency plan change entry")
                    cid = change.get("app")
                    if cid != app_id and change.get("dependency") is not True:
                        raise SystemExit(
                            f"app-promote-stable: refusing unexpected non-dependency install plan entry '{cid}'"
                        )
                install_proc = subprocess.run(
                    [*install_cmd, "--accept-dependency-plan", plan_hash],
                    cwd=str(session_dir),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
                if install_proc.stderr.strip():
                    print(redact(install_proc.stderr.strip()), file=sys.stderr, flush=True)
        if install_proc.returncode != 0:
            if not install_proc.stderr.strip() and install_proc.stdout.strip():
                print(redact(install_proc.stdout.strip()), file=sys.stderr, flush=True)
            raise SystemExit(
                f"app-promote-stable: Homebrew stable install of '{app_id}' from {env_name} next failed "
                f"(exit {install_proc.returncode})"
            )

        status_proc = subprocess.run(
            [
                lastdb_bin, "dev", "--session", "promote", "exec", "owner", "--",
                lastdb_bin, "app", "status", app_id, "--check", "--json",
            ],
            cwd=str(session_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if status_proc.stderr.strip():
            print(redact(status_proc.stderr.strip()), file=sys.stderr, flush=True)
        if status_proc.returncode != 0:
            raise SystemExit(
                f"app-promote-stable: Homebrew stable 'lastdb app status {app_id} --check' failed "
                f"(exit {status_proc.returncode})"
            )
        rows = json.loads(status_proc.stdout)
        entry = next((r for r in rows if isinstance(r, dict) and r.get("app") == app_id), None)
        if entry is None:
            raise SystemExit(f"app-promote-stable: app status missing '{app_id}'")
        if entry.get("state") != "current":
            raise SystemExit(
                f"app-promote-stable: expected state 'current', got '{entry.get('state')}'"
            )
        if entry.get("installed_release") != target_sha:
            raise SystemExit(
                f"app-promote-stable: installed release '{entry.get('installed_release')}' "
                f"does not match expected commit '{target_sha}'"
            )
        if entry.get("probe") is not None:
            raise SystemExit(f"app-promote-stable: probe reported failure: {entry.get('probe')}")
        return daemon_build or "stable"
    finally:
        subprocess.run(
            [lastdb_bin, "dev", "--session", "promote", "down", "--delete"],
            cwd=str(session_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        shutil.rmtree(session_dir, ignore_errors=True)


def qualify_private(lastdb_bin: str, worktree: Path, app_id: str, env_name: str) -> None:
    env = clean_qual_env(lastdb_bin, env_name)
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    copy_dir = Path(tempfile.mkdtemp(prefix="ldb-qual-priv-", dir=scratch_parent)).resolve()
    target = copy_dir / "checkout"
    try:
        shutil.copytree(worktree, target, symlinks=True)
        configure_edgevector_source_auth(env, copy_dir)
        proc = subprocess.run(
            [lastdb_bin, "dev", "check", "--json"],
            cwd=str(target),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.stderr.strip():
            print(redact(proc.stderr.strip()), file=sys.stderr, flush=True)
        if proc.returncode != 0:
            if not proc.stderr.strip() and proc.stdout.strip():
                print(redact(proc.stdout.strip()), file=sys.stderr, flush=True)
            raise SystemExit(
                f"app-promote-stable: Homebrew stable 'lastdb dev check' failed for '{app_id}' "
                f"(exit {proc.returncode})"
            )
        report = json.loads(proc.stdout)
        if report.get("ok") is not True or report.get("app") != app_id:
            raise SystemExit(
                f"app-promote-stable: Homebrew stable 'lastdb dev check' did not pass for '{app_id}'"
            )
    finally:
        shutil.rmtree(copy_dir, ignore_errors=True)


def ensure_canonical_origin() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        return
    canonical = f"https://github.com/{repo}.git"
    current = git_output("remote", "get-url", "origin")
    if current != canonical:
        subprocess.run(["git", "remote", "set-url", "origin", canonical], check=True, timeout=30)


def mode_promote() -> None:
    rel = manifest_rel_path()
    target_sha = os.environ.get("TARGET_SHA", "").strip()
    if not SHA40_RE.fullmatch(target_sha):
        raise SystemExit("app-promote-stable: TARGET_SHA must be a 40-character commit SHA")
    lastdb_bin = os.environ.get("LASTDB_BIN", "").strip()
    if not lastdb_bin or not Path(lastdb_bin).is_file():
        raise SystemExit("app-promote-stable: LASTDB_BIN must point to the Homebrew stable lastdb binary")
    hb_version = os.environ.get("HOMEBREW_LASTDB_VERSION", "unknown").strip() or "unknown"
    raw_token = os.environ.get("LASTDB_PUBLISH_KEY", "")
    env_name, _, scoped_app = decode_publish_key(raw_token)
    registry_api_url = resolve_registry_api_url(env_name)

    ensure_canonical_origin()
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    scratch = Path(tempfile.mkdtemp(prefix="ldb-promote-", dir=scratch_parent)).resolve()
    wt = scratch / "worktree"
    empty_home = scratch / "home"
    apps_root = scratch / "apps"
    empty_home.mkdir(mode=0o700)
    apps_root.mkdir(mode=0o700)
    worktree_added = False
    try:
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt), target_sha],
            check=True,
            timeout=60,
        )
        worktree_added = True
        manifest_path = wt / rel
        app_id, version, audience, deps = load_manifest_data(
            manifest_path.read_text(encoding="utf-8"), f"{target_sha[:12]}:{rel}"
        )
        if scoped_app is not None and scoped_app != app_id:
            raise SystemExit(
                f"app-promote-stable: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'"
            )

        if audience == "private":
            qualify_private(lastdb_bin, wt, app_id, env_name)
            qual_note = f"`lastdb dev check` on Homebrew stable `{hb_version}`"
        else:
            daemon_build = qualify_public(lastdb_bin, env_name, app_id, target_sha)
            qual_note = (
                f"signed `{env_name}` `next` install + `lastdb app status --check` "
                f"on Homebrew stable `{daemon_build}`"
            )

        pub_env = clean_qual_env(lastdb_bin, env_name)
        pub_env["LASTDB_PUBLISH_KEY"] = raw_token
        pub_env["LASTDB_APPS_ROOT"] = str(apps_root)
        if (
            env_name == "dev"
            and os.environ.get("LASTDB_REGISTRY_API_URL", "").strip()
            and not pub_env.get("LASTDB_APP_REGISTRY_URL", "").strip()
        ):
            pub_env["LASTDB_APP_REGISTRY_URL"] = registry_api_url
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
                "stable",
                "--json",
            ],
            cwd=str(wt),
            env=pub_env,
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
                f"app-promote-stable: lastdb app publish --channel stable exited {proc.returncode}"
            )
        reply = json.loads(proc.stdout)
        if (
            reply.get("status") != "listed"
            or reply.get("app_id") != app_id
            or reply.get("channel") != "stable"
        ):
            raise SystemExit("app-promote-stable: registry reply did not confirm stable listing")
        api_version = reply.get("api_version")
        dep_note = ", ".join(f"`{k}` (`{v}`)" for k, v in sorted(deps.items())) if deps else "none"
        set_output("promoted", "true")
        write_summary(
            f"### Qualified & promoted `{app_id}` `{version}` to `{env_name}` `stable`\n\n"
            f"- Commit: `{target_sha}`\n"
            f"- App API version: `{api_version}`\n"
            f"- Audience: `{audience}`\n"
            f"- Homebrew stable LastDB: `{hb_version}`\n"
            f"- Qualification: {qual_note}\n"
            f"- Verified `{env_name}` `stable` dependencies: {dep_note}\n"
        )
    finally:
        if worktree_added:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt)],
                check=False,
                timeout=30,
            )
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("check", "promote"), required=True)
    args = parser.parse_args()
    if args.mode == "check":
        mode_check()
    else:
        mode_promote()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
