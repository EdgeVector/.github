#!/usr/bin/env python3
"""Qualify a next-listed app against Homebrew stable LastDB and promote to stable."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from candidate import candidate_version, check_pair
from qualify_env import COMPAT, WaitingForStable, publish_stable_release, qualify_private, qualify_public
from registry_verify import (
    load_shared_checks,
    require_next_listing_sha,
    require_stable_listing_sha,
    resolve_registry_index_url,
    verify_stable_dependencies,
)


SHARED = load_shared_checks()
CALLER = "app-promote-stable"
APP_ID_RE = re.compile(r"^[a-z0-9-]{1,40}$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def load_manifest_data(
    raw_text: str, label: str
) -> tuple[str, str, str, int, dict[str, str]]:
    data = json.loads(raw_text)
    app_id = data.get("app_id", "")
    version = data.get("version", "")
    audience = data.get("audience") or "public"
    app_api_version = data.get("app_api_version")
    if not isinstance(app_id, str) or not APP_ID_RE.fullmatch(app_id):
        raise SystemExit(f"{CALLER}: {label} has missing or invalid app_id")
    if not isinstance(version, str) or not version.strip() or version.strip() != version:
        raise SystemExit(f"{CALLER}: {label} has missing or invalid version")
    if audience not in ("public", "private"):
        raise SystemExit(f"{CALLER}: {label} has invalid audience '{audience}'")
    if type(app_api_version) is not int or app_api_version < 1:
        raise SystemExit(
            f"{CALLER}: {label} has missing or invalid app_api_version "
            "(strict contracts require a positive integer)"
        )
    deps_raw = data.get("dependencies")
    deps: dict[str, str] = {}
    if isinstance(deps_raw, dict):
        for dep_id, spec in deps_raw.items():
            if not isinstance(dep_id, str) or not APP_ID_RE.fullmatch(dep_id) or not isinstance(spec, str):
                raise SystemExit(f"{CALLER}: {label} has malformed dependencies entry")
            deps[dep_id] = spec
    elif deps_raw not in (None, []):
        raise SystemExit(f"{CALLER}: {label} has malformed dependencies field")
    return app_id, version, audience, app_api_version, deps


def manifest_rel_path() -> str:
    raw = os.environ.get("PUBLISH_MANIFEST", "lastdb-app.json").strip() or "lastdb-app.json"
    repo_root = Path(SHARED.git_output("rev-parse", "--show-toplevel")).resolve(strict=True)
    manifest_abs = Path(raw).resolve(strict=True)
    try:
        return manifest_abs.relative_to(repo_root).as_posix()
    except ValueError:
        raise SystemExit(f"{CALLER}: manifest path must be inside the repository") from None


def _should_skip_existing_stable(
    interfaces: list[dict],
    tarball_shas: set[str] | None,
    app_id: str,
    version: str,
    env_name: str,
    head_sha: str,
) -> bool:
    same_stable = next(
        (
            row for row in interfaces
            if row.get("channel") == "stable"
            and row.get("status") == "listed"
            and row.get("app_version") == version
        ),
        None,
    )
    if same_stable is None:
        return False
    listed_sha = str(same_stable.get("sha") or "")
    if listed_sha.lower() != head_sha.lower():
        SHARED.write_summary(
            f"Skipped stable promotion: `{app_id}` `{version}` is already listed on `{env_name}` `stable` "
            f"at `{listed_sha[:12]}`; bump `version` in `lastdb-app.json` to publish `{head_sha[:12]}`."
        )
        return True
    if tarball_shas is None or listed_sha.lower() in tarball_shas:
        SHARED.write_summary(
            f"Already listed: `{app_id}` `{version}` on `{env_name}` `stable` at `{head_sha[:12]}`."
        )
        return True
    SHARED.write_summary(
        f"Proceeding with stable promotion: `{app_id}` `{version}` is listed on `{env_name}` `stable` "
        f"at `{head_sha[:12]}` without an uploaded S3 tarball."
    )
    return False


def mode_check() -> None:
    candidate = candidate_version()
    rel = manifest_rel_path()
    app_id, version, _, app_api_version, _ = load_manifest_data(
        Path(rel).read_text(encoding="utf-8"), rel
    )
    head_sha = SHARED.git_output("rev-parse", "HEAD")
    SHARED.set_output("app_id", app_id)
    SHARED.set_output("version", version)
    SHARED.set_output("app_api_version", str(app_api_version))
    SHARED.set_output("target_sha", head_sha)

    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    check_name = os.environ.get("REQUIRE_CHECK_NAME", "").strip()
    if candidate and (head_sha != os.environ.get("GITHUB_SHA") or not check_name):
        raise SystemExit(f"{CALLER}: candidate promotion requires the dispatched commit and its CI gate")
    if candidate or SHARED.parse_bool("REQUIRE_MAIN_TIP", True, CALLER):
        if not repo:
            raise SystemExit(f"{CALLER}: GITHUB_REPOSITORY is required for require-main-tip")
        if not SHARED.require_main_tip(repo, head_sha, CALLER, "stable promotion"):
            if candidate:
                raise SystemExit(f"{CALLER}: the dispatched commit is no longer the main tip")
            SHARED.set_output("should_promote", "false")
            return

    if check_name:
        if not repo:
            raise SystemExit(f"{CALLER}: GITHUB_REPOSITORY is required for require-check-name")
        SHARED.require_check_success(repo, head_sha, check_name, CALLER)

    env_name, api_key, scoped_app = SHARED.decode_publish_key(
        os.environ.get("LASTDB_PUBLISH_KEY", ""), CALLER
    )
    if scoped_app is not None and scoped_app != app_id:
        raise SystemExit(
            f"{CALLER}: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'"
        )
    registry_api_url = SHARED.resolve_registry_api_url(env_name, CALLER)

    interfaces, tarball_shas = SHARED.fetch_owned_state(
        registry_api_url, app_id, api_key, CALLER, f"edgevector-{CALLER}"
    )
    interfaces = [row for row in interfaces if row["api_version"] == app_api_version]
    if SHARED.parse_bool("SKIP_IF_UNCHANGED", True, CALLER) and _should_skip_existing_stable(
        interfaces, tarball_shas, app_id, version, env_name, head_sha
    ):
        if candidate:
            raise SystemExit(f"{CALLER}: the version is already on stable. No candidate was qualified")
        SHARED.set_output("should_promote", "false")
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
            f"{CALLER}: '{app_id}' '{version}' is not listed on '{env_name}' 'next'; "
            "publish to next before promoting to stable"
        )
    target_sha = str(next_row.get("sha") or "").strip()
    if not SHA40_RE.fullmatch(target_sha):
        raise SystemExit(f"{CALLER}: next listing for '{app_id}' '{version}' has invalid sha")

    if candidate and target_sha != os.environ.get("CANDIDATE_APP_SHA"):
        raise SystemExit(f"{CALLER}: candidate promotion requires the selected production next commit")
    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", target_sha, head_sha],
        capture_output=True, text=True, timeout=30,
    )
    if ancestor.returncode != 0:
        raise SystemExit(
            f"{CALLER}: next-listed commit {target_sha} is not an ancestor of HEAD {head_sha} "
            "(ensure actions/checkout uses fetch-depth: 0)"
        )
    t_app_id, t_version, t_audience, t_app_api_version, t_deps = load_manifest_data(
        SHARED.git_output("show", f"{target_sha}:{rel}"), f"{target_sha[:12]}:{rel}"
    )
    if t_app_id != app_id or t_version != version:
        raise SystemExit(
            f"{CALLER}: manifest at {target_sha[:12]} ({t_app_id} {t_version}) "
            f"does not match HEAD ({app_id} {version})"
        )
    if t_app_api_version != app_api_version:
        raise SystemExit(
            f"{CALLER}: manifest at {target_sha[:12]} app_api_version {t_app_api_version} "
            f"does not match HEAD app_api_version {app_api_version}"
        )
    if candidate and (env_name != "prod" or t_audience != "public"):
        raise SystemExit(f"{CALLER}: candidate qualification requires the signed public production listing")
    if env_name == "dev" and t_audience != "private":
        resolve_registry_index_url(env_name, SHARED)

    if t_audience == "public":
        require_next_listing_sha(
            env_name, app_id, version, target_sha, app_api_version, SHARED
        )

    # A dispatched candidate must qualify now. Only ordinary release runs may wait.
    if candidate:
        if os.environ.get("CANDIDATE_APP_API") != str(app_api_version):
            raise SystemExit(f"{CALLER}: verified Homebrew candidate {candidate} must serve app API {app_api_version}")
    else:
        try:
            stable_api, stable_ver, stable_tag = COMPAT.homebrew_stable_app_api()
        except SystemExit as exc:
            SHARED.write_summary(f"{CALLER}: could not resolve Homebrew stable app API ({exc})")
            raise
    if not candidate and stable_api != app_api_version:
        msg = COMPAT.waiting_message(
            app_api_version, stable_api, f"Homebrew {stable_tag} / {stable_ver}"
        )
        SHARED.write_summary(
            f"### Waiting for Homebrew stable\n\n`{msg}`\n\n"
            f"`{app_id}` `{version}` stays on `{env_name}` `next` until stable "
            f"serves app API `{app_api_version}`; promotion will retry automatically."
        )
        print(f"::notice title=LastDB stable::{msg}", flush=True)
        SHARED.set_output("target_sha", target_sha)
        SHARED.set_output("should_promote", "false")
        SHARED.set_output("waiting", "true")
        SHARED.set_output("waiting_message", msg)
        return

    verify_stable_dependencies(
        env_name, app_id, version, t_deps, SHARED, app_api_version
    )
    SHARED.set_output("target_sha", target_sha)
    SHARED.set_output("should_promote", "true")
    SHARED.set_output("waiting", "false")


def mode_promote() -> None:
    candidate = candidate_version()
    rel = manifest_rel_path()
    target_sha = os.environ.get("TARGET_SHA", "").strip()
    if not SHA40_RE.fullmatch(target_sha):
        raise SystemExit(f"{CALLER}: TARGET_SHA must be a 40-character commit SHA")
    lastdb_bin = os.environ.get("LASTDB_BIN", "").strip()
    if not lastdb_bin or not Path(lastdb_bin).is_file():
        raise SystemExit(f"{CALLER}: LASTDB_BIN must point to the Homebrew stable lastdb binary")
    hb_version = os.environ.get("HOMEBREW_LASTDB_VERSION", "unknown").strip() or "unknown"
    if candidate:
        if hb_version != candidate:
            raise SystemExit(f"{CALLER}: selected candidate differs from the installed version")
        hashes = {"lastdb": os.environ["CANDIDATE_CLI_SHA256"], "lastdbd": os.environ["CANDIDATE_DAEMON_SHA256"]}
        check_pair(Path(lastdb_bin).parent, hashes)
    raw_token = os.environ.get("LASTDB_PUBLISH_KEY", "")
    env_name, _, scoped_app = SHARED.decode_publish_key(raw_token, CALLER)
    registry_api_url = SHARED.resolve_registry_api_url(env_name, CALLER)

    SHARED.ensure_canonical_origin()
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    scratch = Path(tempfile.mkdtemp(prefix="ldb-promote-", dir=scratch_parent)).resolve()
    wt = scratch / "worktree"
    empty_home = scratch / "home"
    apps_root = scratch / "apps"
    empty_home.mkdir(mode=0o700)
    apps_root.mkdir(mode=0o700)
    worktree_added = False
    try:
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), target_sha], check=True, timeout=60)
        worktree_added = True
        manifest_path = wt / rel
        app_id, version, audience, app_api_version, deps = load_manifest_data(
            manifest_path.read_text(encoding="utf-8"), f"{target_sha[:12]}:{rel}"
        )
        if scoped_app is not None and scoped_app != app_id:
            raise SystemExit(f"{CALLER}: LASTDB_PUBLISH_KEY is scoped to '{scoped_app}', not '{app_id}'")
        if audience == "private":
            qualify_private(
                lastdb_bin, wt, app_id, env_name, app_api_version, hb_version, SHARED
            )
            qual_note = f"`lastdb dev check` on Homebrew stable `{hb_version}`"
        else:
            daemon_build = qualify_public(
                lastdb_bin,
                env_name,
                app_id,
                target_sha,
                app_api_version,
                hb_version,
                SHARED,
                deps=deps,
            )
            qual_note = (
                f"signed `{env_name}` `next` install + `lastdb app status --check` "
                f"on Homebrew stable `{daemon_build}`"
            )
        if candidate:
            check_pair(Path(lastdb_bin).parent, hashes)
            if not SHARED.require_main_tip(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"],
                                          CALLER, "stable promotion"):
                raise SystemExit(f"{CALLER}: main changed during candidate qualification")
        reply = publish_stable_release(
            lastdb_bin, wt, manifest_path, empty_home, apps_root,
            raw_token, env_name, registry_api_url, app_id, SHARED,
        )
        if audience == "public":
            require_stable_listing_sha(env_name, app_id, version, target_sha, app_api_version, SHARED)
        dep_note = ", ".join(f"`{k}` (`{v}`)" for k, v in sorted(deps.items())) if deps else "none"
        SHARED.set_output("promoted", "true")
        SHARED.write_summary(
            f"### Qualified & promoted `{app_id}` `{version}` to `{env_name}` `stable`\n\n"
            f"- Commit: `{target_sha}`\n"
            f"- App API version: `{reply.get('api_version', app_api_version)}`\n"
            f"- Audience: `{audience}`\n"
            f"- Homebrew {'candidate' if candidate else 'stable'} LastDB: `{hb_version}`\n"
            f"- Qualification: {qual_note}\n"
            f"- Verified `{env_name}` `stable/api/{app_api_version}` dependencies: {dep_note}\n"
        )
    except WaitingForStable as waiting:
        if candidate:
            raise SystemExit(f"{CALLER}: candidate qualification failed ({waiting})") from None
        SHARED.set_output("promoted", "false")
        SHARED.set_output("waiting", "true")
        SHARED.set_output("waiting_message", str(waiting))
        SHARED.write_summary(
            f"### Waiting for Homebrew stable\n\n`{waiting}`\n\n"
            "Promotion skipped as a neutral success; it retries when stable catches up."
        )
        print(f"::notice title=LastDB stable::{waiting}", flush=True)
    finally:
        if worktree_added:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], check=False, timeout=30)
        shutil.rmtree(scratch, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("check", "promote"), required=True)
    args = parser.parse_args()
    try:
        mode_check() if args.mode == "check" else mode_promote()
    except WaitingForStable as waiting:
        if candidate_version():
            raise SystemExit(f"{CALLER}: candidate qualification failed ({waiting})") from None
        SHARED.set_output("should_promote", "false")
        SHARED.set_output("promoted", "false")
        SHARED.set_output("waiting", "true")
        SHARED.set_output("waiting_message", str(waiting))
        SHARED.write_summary(f"### Waiting for Homebrew stable\n\n`{waiting}`")
        print(f"::notice title=LastDB stable::{waiting}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
