"""Bind a small Homebrew release lookup to native provenance. Never execute the archive."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app-api-compat"))
import compat

ARCHIVE = "lastdb-aarch64-apple-darwin.tar.gz"
MANIFEST = "lastdb-aarch64-apple-darwin.manifest.json"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit("stable-recheck: " + message)


def run(*args: str) -> bytes:
    return subprocess.check_output(["gh", *args], timeout=120, stdin=subprocess.DEVNULL)


def published() -> dict:
    release = json.loads(run("api", f"repos/{compat.HOMEBREW_REPO}/releases/latest"))
    require(
        release["draft"] is False
        and release["prerelease"] is False
        and release["author"]["login"] == "github-actions[bot]",
        "expected a public tap promotion",
    )
    require(
        re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", release["tag_name"]),
        "invalid stable tag",
    )
    return release


def asset(release: dict, name: str) -> dict:
    files = [f for f in release["assets"] if f["name"] == name]
    require(len(files) == 1 and files[0]["state"] == "uploaded", f"expected one {name}")
    return files[0]


def verified_manifest(release: dict) -> dict:
    """Authenticate a public tap release before using its archive or binary hashes."""
    tag = release["tag_name"]
    metadata = asset(release, MANIFEST)
    require(0 < metadata["size"] <= 1_048_576, "invalid manifest size")
    with tempfile.TemporaryDirectory() as folder:
        run(
            "release",
            "download",
            tag,
            "-R",
            compat.HOMEBREW_REPO,
            "-D",
            folder,
            "-p",
            MANIFEST,
        )
        path = Path(folder) / MANIFEST
        raw = path.read_bytes()
        require(
            len(raw) == metadata["size"]
            and "sha256:" + hashlib.sha256(raw).hexdigest() == metadata["digest"],
            "tap manifest changed",
        )
        document = json.loads(raw)
        revision = document["source_git_oid"]
        require(compat.SHA40_RE.fullmatch(revision), "invalid native source")
        run(
            "attestation",
            "verify",
            str(path),
            "--repo",
            compat.LASTDB_REPO,
            "--signer-workflow",
            compat.LASTDB_REPO + "/.github/workflows/stable-release.yml",
            "--source-digest",
            revision,
            "--signer-digest",
            revision,
            "--source-ref",
            "refs/heads/main",
            "--deny-self-hosted-runners",
        )

    require(
        document["schema"] == "lastdb.mini.bundle.v1"
        and document["target"] == "aarch64-apple-darwin"
        and document["signing"] == "developer-id"
        and tag == "v" + document["version"],
        "attested manifest differs from promoted version, signing or platform",
    )
    bundle, uploaded = document["artifact"], asset(release, ARCHIVE)
    digest = bundle["sha256"]
    require(
        bundle["file"] == ARCHIVE
        and 0 < bundle["size"] == uploaded["size"]
        and re.fullmatch(r"[a-f0-9]{64}", digest)
        and "sha256:" + digest == uploaded["digest"],
        "tap archive differs from the attested manifest",
    )
    return document


def verified_release() -> tuple[str, str, str, int]:
    release = published()
    document = verified_manifest(release)
    revision = document["source_git_oid"]
    return (
        release["tag_name"],
        revision,
        document["artifact"]["sha256"],
        compat.app_api_for_revision(revision),
    )


def main() -> None:
    tag, revision, digest, api = verified_release()
    manifest = os.environ.get("APP_MANIFEST")
    wanted = None
    if manifest:
        path = Path(manifest).resolve(strict=True)
        require(
            path.is_relative_to(Path.cwd().resolve()),
            "manifest is outside the checkout",
        )
        wanted = compat.read_manifest_app_api(path)
        require(wanted is not None, "the local app must declare app_api_version")
    ready, reason = compat.decide(
        channel="stable",
        release_app_api=api,
        required_app_api=wanted,
        release_label=tag,
    )
    compat.write_summary(
        f"Attested stable {tag} · native source `{revision}` · archive `{digest}`"
    )
    compat.write_summary(reason if wanted else f"App API {api}")
    for key, value in {
        "tag": tag,
        "revision": revision,
        "sha256": digest,
        "api": str(api),
        "compatible": str(ready).lower(),
    }.items():
        compat.write_github_output(key, value)


if __name__ == "__main__":
    main()
