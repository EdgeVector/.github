"""Qualify an exact signed private next release on a disposable local node."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def save_existing_private_list(root: Path, env: str, app: str, metadata: dict) -> None:
    """Recreate the native CLI's v1 private-list store from an authenticated owner read.

    A fresh publish already creates this store. A retry of a successful publish
    has no retained home, so use the same owner metadata without republishing.
    The prefix never leaves the private temporary directory or enters output.
    """
    account, prefix = metadata.get("account"), metadata.get("private_prefix")
    if (
        metadata.get("audience") != "private"
        or env not in ("prod", "dev")
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", account or "")
        or not re.fullmatch(r"[0-9a-f]{32}", prefix or "")
    ):
        raise SystemExit("app-publish: private owner metadata is unavailable")
    write_private_store(root / "private-lists.json", {f"{env}:{account}:{app}": prefix})


def write_private_store(path: Path, lists: dict) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"version": 1, "lists": lists}, stream)


def qualify_private(lastdb_bin: str, apps_root: Path, app: str, version: str, sha: str) -> None:
    store = apps_root / "private-lists.json"
    if not store.is_file() or store.is_symlink() or store.stat().st_mode & 0o077:
        raise SystemExit("app-publish: private registry locator was not saved securely")

    cli = Path(lastdb_bin).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ldb-q-", dir="/tmp") as temporary:
        base = Path(temporary).resolve()
        home = base / "h"
        (home / ".local/bin").mkdir(mode=0o700, parents=True)
        (home / ".local/bin/lastdb").symlink_to(cli)
        (base / "tmp").mkdir(mode=0o700)
        # Deliberately construct a fresh environment. The publishing key, GitHub
        # credentials, cloud credentials and workflow secrets never reach these
        # processes or the local relay.
        env = {
            "HOME": str(home),
            "PATH": str(home / ".local/bin") + os.pathsep + str(cli.parent) + os.pathsep + os.environ.get("PATH", os.defpath),
            "TMPDIR": str(base / "tmp"),
            "XDG_STATE_HOME": str(base / "state"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "LASTDB_TELEMETRY": "off",
            "LASTDB_SUPPRESS_RECOVERY_PHRASE": "1",
            "DO_NOT_TRACK": "1",
            "CI": "true",
        }

        def run(stage: str, args: list[str], timeout: int = 180, allowed: tuple[int, ...] = (0,)) -> str:
            try:
                result = subprocess.run(
                    [str(cli), *args], cwd=base, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=timeout, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise SystemExit(f"app-publish: private qualification {stage} could not finish") from None
            if result.returncode not in allowed:
                # CLI diagnostics may include private registry metadata.
                raise SystemExit(f"app-publish: private qualification {stage} failed (exit {result.returncode})")
            return result.stdout

        def report(stage: str, args: list[str], timeout: int = 180, allowed: tuple[int, ...] = (0,)) -> dict:
            try:
                return json.loads(run(stage, args, timeout, allowed))
            except ValueError:
                raise SystemExit(f"app-publish: private qualification {stage} returned invalid JSON") from None

        def on_node(*args: str) -> list[str]:
            return ["dev", "exec", "owner", "--", "env", f"PATH={env['PATH']}", "lastdb", *args]

        def check_status() -> None:
            rows = report("status", on_node("app", "status", app, "--check", "--json"))
            items = rows.get("items", [])
            matching = [item for item in items if item.get("app") == app]
            if len(matching) != 1:
                raise SystemExit("app-publish: private qualification has no unique status")
            row = matching[0]
            receipt = row.get("receipt") or {}
            if not (
                row.get("app") == app and row.get("state") == "current" and row.get("probe") is None
                and receipt.get("app_id") == app and receipt.get("sha") == sha
                and receipt.get("app_version") == version and receipt.get("channel") == "next"
                and receipt.get("trust") == "pinned" and str(receipt.get("index", "")).startswith("private:")
            ):
                raise SystemExit("app-publish: private qualification receipt or health did not match")

        try:
            session = report("start", ["dev", "up", "--json"])
            nodes = session.get("nodes", [])
            relay = session.get("relay") or {}
            if len(nodes) != 1 or nodes[0].get("name") != "owner" or relay.get("kind") != "local" or not relay.get("running"):
                raise SystemExit("app-publish: private qualification did not start its owner")
            node_home = Path(nodes[0]["home"]).resolve()
            if not node_home.is_relative_to(base):
                raise SystemExit("app-publish: private qualification session escaped its temporary home")
            # The dev node uses this root for its installed apps and grants.
            node_apps = node_home.parent / "apps" / node_home.name
            node_apps.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = node_apps / "private-lists.json"
            shutil.copyfile(store, target)
            target.chmod(0o600)
            run("install", on_node("app", "install", app, "--env", "prod", "--channel", "next",
                                   "--accept-install", "--json"), 720)
            check_status()
            upgraded = report("upgrade", on_node("app", "upgrade", app, "--env", "prod", "--channel", "next", "--json"), 720)
            rows = upgraded.get("items", [])
            matching = [item for item in rows if item.get("app") == app]
            if len(matching) != 1 or any(item.get("state") != "current" for item in rows):
                raise SystemExit("app-publish: private qualification upgrade did not remain current")
            check_status()
            manifest = json.loads((node_apps / app / "current/source/lastdb-app.json").read_text())
            # Run declared uninstall steps. Without them, opt-in callers attest
            # that post-install left no running services in the fresh home.
            stopped = [] if (manifest.get("install") or {}).get("uninstall") else ["--post-install-stopped"]
            run("remove", on_node("app", "remove", app, "--delete-data", *stopped, "--json"), 180)
            absent = report("removal status", on_node("app", "status", app, "--json"), allowed=(0, 1))
            items = [item for item in absent.get("items", []) if item.get("app") == app]
            if len(items) != 1 or items[0].get("state") != "not_installed" or os.path.lexists(node_apps / app / "current"):
                raise SystemExit("app-publish: private qualification removal was not complete")
        finally:
            run("cleanup", ["dev", "down", "--delete"])
