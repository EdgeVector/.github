"""Authenticate the public binary pair before installing this caller's signed app."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stable-recheck"))
from release import ARCHIVE, compat, published, require, run, verified_manifest


def version(tag: str) -> tuple[int, ...]:
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "invalid release tag")
    return tuple(map(int, tag[1:].split(".")))


def previous_pair(current: dict, directory: Path) -> None:
    """Use only an earlier signed package that can read the same home."""
    pages = json.loads(run("api", f"repos/{compat.HOMEBREW_REPO}/releases?per_page=100",
                           "--paginate", "--slurp"))
    rows = [row for page in pages for row in page]
    current_version = version(current["tag_name"])
    candidates = [
        row for row in rows
        if not row["draft"] and not row["prerelease"]
        and row["author"]["login"] == "github-actions[bot]"
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", row["tag_name"])
        and version(row["tag_name"]) < current_version
    ]
    require(candidates, "no earlier signed stable release")
    prior = max(candidates, key=lambda row: version(row["tag_name"]))
    old = verified_manifest(prior)
    run("release", "download", prior["tag_name"], "-R", compat.HOMEBREW_REPO,
        "-D", str(directory), "-p", ARCHIVE)
    archive = directory / ARCHIVE
    require(hashlib.sha256(archive.read_bytes()).hexdigest() == old["artifact"]["sha256"],
            "prior archive differs from its signed release")
    target = directory / "prior"
    target.mkdir()
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(target)], check=True)
    (cli,) = target.rglob("lastdb")
    (directory / "prior.json").write_text(json.dumps({
        "version": old["version"], "pair": str(cli.parent),
    }))


def main() -> None:
    current = published()
    document = verified_manifest(current)
    if sys.argv[1:] == ["confirm"]:
        first = json.loads((Path(os.environ["PLAN"]) / "release.json").read_text())
        require(document == first, "the promoted release changed during installation")
        print("app_installation_verified " + json.dumps({
            "schema": "lastdb.app.install.outcome/v1", "state": "verified",
            "version": document["version"], "native_source": document["source_git_oid"],
            "operation": os.environ["OPERATION"],
        }, sort_keys=True))
        return

    manifest = Path("lastdb-app.json")
    require(not manifest.is_symlink(), "unexpected app manifest symlink")
    wanted = compat.read_manifest_app_api(manifest)
    require(wanted is not None, "missing manifest app API")
    revision = document["source_git_oid"]
    ready, reason = compat.decide(
        channel="stable",
        release_app_api=compat.app_api_for_revision(revision),
        required_app_api=wanted,
        release_label=current["tag_name"],
    )
    compat.write_summary(reason)
    compat.write_github_output("compatible", str(ready).lower())
    if not ready:
        return
    directory = Path(tempfile.mkdtemp(prefix="signed-install-", dir=os.environ["RUNNER_TEMP"]))
    (directory / "release.json").write_text(json.dumps(document))
    mode = os.environ["OPERATION"]
    require(mode in {"install", "upgrade"}, "unknown operation")
    if mode == "upgrade":
        previous_pair(current, directory)
    compat.write_github_output("directory", str(directory))
    compat.write_github_output("revision", revision)
    compat.write_summary(f"Native source `{revision}` · archive `{document['artifact']['sha256']}`")


if __name__ == "__main__":
    main()
