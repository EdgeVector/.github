#!/usr/bin/env python3
"""Isolated qualification and promotion runners for app-promote-stable."""

from __future__ import annotations

import importlib.util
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
from receipts import checked_apps
from registry_verify import (
    fetch_signed_list,
    find_listed_sha,
    resolve_registry_index_url,
)


def _load_compat():
    path = Path(__file__).resolve().parent.parent / "app-api-compat" / "compat.py"
    spec = importlib.util.spec_from_file_location("app_api_compat_compat", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"app-promote-stable: missing {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COMPAT = _load_compat()
WaitingForStable = COMPAT.WaitingForStable

CALLER = "app-promote-stable"
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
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
    "EDGEVECTOR_SOURCE_TOKEN",
    "EDGEVECTOR_APP_ID",
    "EDGEVECTOR_APP_PRIVATE_KEY",
    "INPUT_DEV_ENVIRONMENTS_JSON",
)


def load_source_auth_helper():
    helper_path = Path(__file__).resolve().parent.parent / "edgevector-source-auth" / "mint_app_token.py"
    spec = importlib.util.spec_from_file_location("edgevector_mint_app_token", helper_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"{CALLER}: missing source auth helper at {helper_path}")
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


def clean_qual_env(lastdb_bin: str, env_name: str, shared) -> dict[str, str]:
    raw_dev_json = shared.dev_environments_raw() if env_name == "dev" else ""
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
    """Configure isolated Git smart HTTP clones for private EdgeVector dependencies."""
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
            caller=CALLER,
        )
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None

    config_path = helper.write_edgevector_gitconfig(config_dir / "gitconfig", token)
    env["GIT_CONFIG_GLOBAL"] = str(config_path)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    disallowed = {t for t in (explicit_source, token if auth_mode == "github-app" else "") if t}
    _strip_source_token_from_gh_env(env, disallowed)


def resolve_rust_sysroot_bin(env: dict[str, str]) -> str | None:
    """Resolve rustc/cargo toolchain bin dir before HOME is isolated."""
    try:
        out = subprocess.check_output(
            ["rustc", "--print", "sysroot"],
            env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=10,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    cand = Path(out) / "bin" if out else None
    return str(cand) if cand and cand.is_dir() else None


def _run_logged(
    cmd: list[str], cwd: Path, env: dict[str, str], timeout: int, shared
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
    )
    if proc.stderr.strip():
        print(shared.redact(proc.stderr.strip()), file=sys.stderr, flush=True)
    return proc


def apply_dev_registry_index_override(env: dict[str, str], env_name: str, shared) -> None:
    """Map LASTDB_REGISTRY_INDEX_URL into LASTDB_REGISTRY_INDEX for DEV LastDB CLI calls."""
    registry_index_url = resolve_registry_index_url(env_name, shared)
    if (
        env_name == "dev"
        and os.environ.get("LASTDB_REGISTRY_INDEX_URL", "").strip()
        and not env.get("LASTDB_REGISTRY_INDEX", "").strip()
    ):
        env["LASTDB_REGISTRY_INDEX"] = registry_index_url


def _prepare_qual_session(lastdb_bin: str, env_name: str, shared) -> tuple[Path, dict[str, str]]:
    env = clean_qual_env(lastdb_bin, env_name, shared)
    apply_dev_registry_index_override(env, env_name, shared)
    # Keep Unix socket paths well under macOS 104-byte sun_path limit.
    session_dir = Path(tempfile.mkdtemp(prefix="ldb-q-", dir="/tmp")).resolve()
    os.chmod(session_dir, 0o700)
    qual_home = session_dir / "home"
    qual_bin = qual_home / ".local" / "bin"
    qual_bin.mkdir(parents=True, mode=0o700)
    (qual_bin / "lastdb").symlink_to(Path(lastdb_bin).resolve(strict=True))
    real_home = Path.home()
    for var_name, rel_dir in (("RUSTUP_HOME", ".rustup"), ("CARGO_HOME", ".cargo"), ("BUN_INSTALL", ".bun")):
        if var_name not in env and (real_home / rel_dir).is_dir():
            env[var_name] = str(real_home / rel_dir)
    rust_sysroot_bin = resolve_rust_sysroot_bin(env)
    env["HOME"] = str(qual_home)
    extra_path = [str(qual_bin)] + ([rust_sysroot_bin] if rust_sysroot_bin else [])
    env["PATH"] = os.pathsep.join(extra_path) + os.pathsep + env.get("PATH", os.defpath)
    configure_edgevector_source_auth(env, session_dir)
    return session_dir, env


def _blocked_homebrew_app_api(
    env_name: str,
    app_id: str,
    target_sha: str,
    app_api_version: int,
    hb_version: str,
    visible_sha: str | None,
    detail: str,
    stable_has: int | None = None,
) -> WaitingForStable:
    """Stable cannot serve this app API plane: neutral wait, not a hard failure."""
    has: int | str = stable_has if isinstance(stable_has, int) else f"not {app_api_version}"
    visible = f"visible `{visible_sha}`" if visible_sha else "no matching next listing"
    extra = (
        f"Homebrew `{hb_version}` cannot qualify '{app_id}' on `{env_name}` "
        f"next/api/{app_api_version} (target `{target_sha[:12]}`; {visible}; {detail})"
    )
    if os.environ.get("CANDIDATE_VERSION"):
        raise SystemExit(f"{CALLER}: {extra}")
    return WaitingForStable(app_api_version, has, extra)


def assert_homebrew_sees_next_target(
    lastdb_bin: str,
    env_name: str,
    app_id: str,
    target_sha: str,
    app_api_version: int,
    hb_version: str,
    shared,
) -> None:
    """Refuse promotion before install when Homebrew stable reads a different API plane.

    A LastDB node reads only `<channel>/api/<APP_API_VERSION>/releases.signed.json`.
    Homebrew stable that still serves app API 1 will install the api/1 next listing
    even when the promote target lives on api/2.
    """
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    probe_dir = Path(tempfile.mkdtemp(prefix="ldb-api-probe-", dir=scratch_parent)).resolve()
    empty_home = probe_dir / "home"
    empty_home.mkdir(mode=0o700)
    env = clean_qual_env(lastdb_bin, env_name, shared)
    apply_dev_registry_index_override(env, env_name, shared)
    try:
        proc = _run_logged(
            [
                lastdb_bin, "--data-dir", str(empty_home),
                "app", "list", app_id,
                "--env", env_name, "--channel", "next", "--json",
            ],
            probe_dir, env, 60, shared,
        )
        visible_sha: str | None = None
        if proc.returncode == 0 and proc.stdout.strip():
            # Both CLIs print one flattened verified entry for a named app.
            # Only the signed v3 wire list nests a base64 release statement.
            entry = decode_json("VersionedInterfaceListEntry", proc.stdout, CALLER)
            if entry["app_id"] != app_id or entry["channel"] != "next" or entry["status"] != "listed":
                raise SystemExit(f"{CALLER}: expected a listed next release of '{app_id}'")
            if entry["api_version"] == app_api_version and SHA40_RE.fullmatch(entry["sha"]):
                visible_sha = entry["sha"]
        if visible_sha == target_sha:
            return

        signed_target = find_listed_sha(
            fetch_signed_list(env_name, shared, channel="next", api_version=app_api_version),
            app_id,
        )
        if visible_sha is None:
            detail = (
                f"exit {proc.returncode}"
                if proc.returncode != 0
                else "list reply had no valid SHA for the required app API"
            )
            if signed_target == target_sha:
                detail = (
                    f"{detail}; signed next/api/{app_api_version} has the promote target"
                )
            raise _blocked_homebrew_app_api(
                env_name, app_id, target_sha, app_api_version, hb_version, None, detail
            )
        detail = f"Homebrew `app list` next sha `{visible_sha}`"
        if signed_target == target_sha and visible_sha != target_sha:
            detail += (
                f"; signed next/api/{app_api_version} has `{target_sha}` "
                "(Homebrew stable is reading a different app API catalogue)"
            )
        raise _blocked_homebrew_app_api(
            env_name, app_id, target_sha, app_api_version, hb_version, visible_sha, detail
        )
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)


def _install_next_for_qual(
    lastdb_bin: str, session_dir: Path, env: dict[str, str], env_name: str, app_id: str, shared
) -> None:
    install_cmd = [
        lastdb_bin, "dev", "--session", "promote", "exec", "owner", "--",
        lastdb_bin, "app", "install", app_id,
        "--env", env_name, "--channel", "next",
        "--accept-install", "--json",
    ]
    # The install includes all dependencies. Each hook still has its CLI deadline.
    limit = 1200 if os.environ.get("CANDIDATE_VERSION") else 600
    proc = _run_logged(install_cmd, session_dir, env, limit, shared)
    if proc.returncode != 0:
        pending: dict = {}
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                pending = parsed
        except ValueError:
            pass
        plan_hash = pending.get("accept_dependency_plan")
        if isinstance(plan_hash, str) and SHA64_RE.fullmatch(plan_hash):
            for change in (pending.get("plan") or {}).get("changes") or []:
                if not isinstance(change, dict):
                    raise SystemExit(f"{CALLER}: malformed dependency plan change entry")
                cid = change.get("app")
                if cid != app_id and change.get("dependency") is not True:
                    raise SystemExit(f"{CALLER}: refusing unexpected non-dependency install plan entry '{cid}'")
            proc = _run_logged([*install_cmd, "--accept-dependency-plan", plan_hash], session_dir, env, limit, shared)
    if proc.returncode != 0:
        if not proc.stderr.strip() and proc.stdout.strip():
            print(shared.redact(proc.stdout.strip()), file=sys.stderr, flush=True)
        raise SystemExit(
            f"{CALLER}: Homebrew stable install of '{app_id}' from {env_name} next failed (exit {proc.returncode})"
        )


def qualify_public(
    lastdb_bin: str,
    env_name: str,
    app_id: str,
    target_sha: str,
    app_api_version: int,
    hb_version: str,
    shared,
    *,
    deps: dict[str, str] | None = None,
) -> str:
    assert_homebrew_sees_next_target(
        lastdb_bin, env_name, app_id, target_sha, app_api_version, hb_version, shared
    )
    session_dir, env = _prepare_qual_session(lastdb_bin, env_name, shared)
    root = None
    try:
        up = _run_logged([lastdb_bin, "dev", "--session", "promote", "up", "--json"], session_dir, env, 120, shared)
        if up.returncode != 0:
            raise SystemExit(f"{CALLER}: Homebrew stable lastdb dev up exited {up.returncode}")
        status = json.loads(up.stdout)
        if os.environ.get("CANDIDATE_VERSION"):
            root = Path(status["directory"])
            if status["session"] != "promote" or not root.is_absolute() or not root.is_dir():
                raise SystemExit(f"{CALLER}: expected the running qualification session")
        owner = next((n for n in (status.get("nodes") or []) if n.get("name") == "owner"), None)
        if not owner or not owner.get("ready"):
            raise SystemExit(f"{CALLER}: Homebrew stable owner dev node is not ready")
        daemon_build = str(owner.get("build") or "")
        if "nightly" in daemon_build.lower():
            raise SystemExit(f"{CALLER}: expected stable daemon build, got '{daemon_build}'")
        candidate = os.environ.get("CANDIDATE_VERSION", "").strip()
        if candidate and (daemon_build != candidate or hb_version != candidate):
            raise SystemExit(f"{CALLER}: expected candidate '{candidate}', got CLI '{hb_version}', daemon '{daemon_build}'")

        _install_next_for_qual(lastdb_bin, session_dir, env, env_name, app_id, shared)
        status_proc = _run_logged(
            [lastdb_bin, "dev", "--session", "promote", "exec", "owner", "--",
             lastdb_bin, "app", "status", *([] if deps else [app_id]), "--check", "--json"],
            session_dir, env, 120, shared,
        )
        if status_proc.returncode != 0:
            raise SystemExit(
                f"{CALLER}: Homebrew stable 'lastdb app status {app_id} --check' failed (exit {status_proc.returncode})"
            )
        entry = checked_apps(status_proc.stdout, app_api_version, app_id, deps or {}, env_name, shared)
        installed = entry.get("installed_release")
        if installed != target_sha:
            raise _blocked_homebrew_app_api(
                env_name,
                app_id,
                target_sha,
                app_api_version,
                hb_version,
                installed if isinstance(installed, str) else None,
                "post-install status sha mismatch",
            )
        return daemon_build or "stable"
    finally:
        down = subprocess.run(
            [lastdb_bin, "dev", "--session", "promote", "down", "--delete"],
            cwd=str(session_dir), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60, check=False,
        )
        if down.returncode != 0 or (root and root.exists()):
            raise SystemExit(f"{CALLER}: qualification session cleanup failed")
        shutil.rmtree(session_dir)


def qualify_private(
    lastdb_bin: str,
    worktree: Path,
    app_id: str,
    env_name: str,
    app_api_version: int,
    hb_version: str,
    shared,
) -> None:
    # Private apps are not installed from the public next catalogue. Homebrew
    # stable still binds only its own APP_API_VERSION; a mismatch fails
    # `lastdb dev check` with the node's version_mismatch contract error.
    env = clean_qual_env(lastdb_bin, env_name, shared)
    scratch_parent = os.environ.get("RUNNER_TEMP") or "/tmp"
    copy_dir = Path(tempfile.mkdtemp(prefix="ldb-qual-priv-", dir=scratch_parent)).resolve()
    target = copy_dir / "checkout"
    try:
        shutil.copytree(worktree, target, symlinks=True)
        configure_edgevector_source_auth(env, copy_dir)
        proc = _run_logged([lastdb_bin, "dev", "check", "--json"], target, env, 600, shared)
        if proc.returncode != 0:
            if not proc.stderr.strip() and proc.stdout.strip():
                print(shared.redact(proc.stdout.strip()), file=sys.stderr, flush=True)
            blob = f"{proc.stderr}\n{proc.stdout}".lower()
            if "version_mismatch" in blob or "app_api" in blob or "app api" in blob:
                raise WaitingForStable(
                    app_api_version,
                    f"not {app_api_version}",
                    f"Homebrew `{hb_version}` lastdb dev check exit {proc.returncode}",
                )
            raise SystemExit(
                f"{CALLER}: Homebrew stable 'lastdb dev check' failed for '{app_id}' "
                f"(exit {proc.returncode}; Homebrew `{hb_version}` must serve app API "
                f"{app_api_version})"
            )
        report = json.loads(proc.stdout)
        if report.get("ok") is not True or report.get("app") != app_id:
            raise SystemExit(f"{CALLER}: Homebrew stable 'lastdb dev check' did not pass for '{app_id}'")
    finally:
        shutil.rmtree(copy_dir, ignore_errors=True)


def publish_stable_release(
    lastdb_bin: str,
    wt: Path,
    manifest_path: Path,
    empty_home: Path,
    apps_root: Path,
    raw_token: str,
    env_name: str,
    registry_api_url: str,
    app_id: str,
    shared,
) -> dict:
    pub_env = clean_qual_env(lastdb_bin, env_name, shared)
    pub_env["LASTDB_PUBLISH_KEY"] = raw_token
    pub_env["LASTDB_APPS_ROOT"] = str(apps_root)
    if (
        env_name == "dev"
        and os.environ.get("LASTDB_REGISTRY_API_URL", "").strip()
        and not pub_env.get("LASTDB_APP_REGISTRY_URL", "").strip()
    ):
        pub_env["LASTDB_APP_REGISTRY_URL"] = registry_api_url
    proc = _run_logged(
        [
            lastdb_bin, "--data-dir", str(empty_home),
            "app", "publish", "--manifest", str(manifest_path), "--channel", "stable", "--json",
        ],
        wt, pub_env, 120, shared,
    )
    if proc.returncode != 0:
        if not proc.stderr.strip() and proc.stdout.strip():
            print(shared.redact(proc.stdout.strip()), file=sys.stderr, flush=True)
        raise SystemExit(f"{CALLER}: lastdb app publish --channel stable exited {proc.returncode}")
    reply = decode_json("AppPublishJson", proc.stdout, CALLER)
    if reply["status"] != "listed":
        raise SystemExit(f"{CALLER}: AppPublishJson status is {reply['status']!r}, expected 'listed'")
    return reply
