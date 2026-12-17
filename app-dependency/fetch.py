#!/usr/bin/env python3
"""Fetch a declared app dependency from the signed LastDB App Registry into a directory.

The release list is the public PROD list. Its Ed25519 signature is checked with the
pinned registry list key that app-promote-stable already uses, and the tarball is
checked against the size and SHA-256 that the signed list names.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(_ROOT), str(_ROOT / "app-promote-stable")]

from lastdb_contract import decode  # noqa: E402
import registry_verify  # noqa: E402
from semver_range import cmp_semver, parse_semver, semver_satisfies  # noqa: E402

CALLER = "app-dependency"
ENV_NAME = "prod"
MAX_TARBALL_BYTES = 64 * 1024 * 1024
registry_verify.CALLER = CALLER


def fail(message: str) -> None:
    raise SystemExit(f"{CALLER}: {message}")


def declared_range(manifest_path: Path, app_id: str) -> str:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"cannot read {manifest_path}: {exc}")
    deps = manifest.get("dependencies") if isinstance(manifest, dict) else None
    spec = deps.get(app_id) if isinstance(deps, dict) else None
    if not isinstance(spec, str) or not spec.strip():
        fail(f"{manifest_path} declares no dependency on '{app_id}'; pass version-range or declare it")
    return spec.strip()


def pick_release(doc: dict, app_id: str, spec: str, api_version: int) -> dict:
    channel = doc.get("channel")
    plane = f"{channel}/api/{api_version}"
    best: dict | None = None
    seen: list[str] = []
    for entry in list(doc.get("releases") or []) + list(doc.get("apps") or []):
        if not isinstance(entry, dict) or entry.get("app_id") != app_id:
            continue
        if entry.get("status") != "listed" or entry.get("api_version") != api_version:
            continue
        version = entry.get("app_version")
        if not isinstance(version, str) or parse_semver(version) is None:
            continue
        seen.append(version)
        try:
            ok = semver_satisfies(version, spec)
        except ValueError as exc:
            fail(f"invalid version range {spec!r}: {exc}")
        if ok and (best is None or cmp_semver(parse_semver(version), parse_semver(best["app_version"])) > 0):
            best = entry
    if best is None:
        if not seen:
            fail(f"{app_id} not published on {plane}")
        listed = ", ".join(sorted(set(seen)))
        fail(f"no listed '{app_id}' release satisfies {spec!r} on {plane} (listed: {listed})")
    return best


def download(url: str, size: int, sha256: str, dest: Path, shared) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": f"edgevector-{CALLER}"}, method="GET")
    try:
        with urllib.request.build_opener(shared.NoRedirect).open(req, timeout=60) as response:
            raw = response.read(MAX_TARBALL_BYTES + 1)
    except urllib.error.HTTPError as exc:
        fail(f"tarball GET {url} returned HTTP {exc.code}")
    if len(raw) != size:
        fail(f"tarball {url} has {len(raw)} bytes; the signed list names {size}")
    actual = hashlib.sha256(raw).hexdigest()
    if actual != sha256:
        fail(f"tarball {url} sha256 {actual} != signed sha256 {sha256}")
    dest.write_bytes(raw)


def extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        # A documentation alias is common in signed source archives.
        # It is not an app input. Never create a link in the destination.
        members = [m for m in tar.getmembers() if not (
            m.issym() and m.name == "CLAUDE.md" and m.linkname == "AGENTS.md"
        )]
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                fail(f"tarball member {member.name!r} escapes the destination")
            if not (member.isfile() or member.isdir()):
                fail(f"tarball member {member.name!r} is not a regular file or directory")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, members=members, filter="data")
        else:
            tar.extractall(dest, members=members)


def write_github(path_var: str, lines: list[str]) -> None:
    target = os.environ.get(path_var)
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--version-range", default="")
    parser.add_argument("--manifest", default="lastdb-app.json")
    parser.add_argument("--channel", default="stable", choices=("stable", "next"))
    parser.add_argument("--api-version", type=int, default=1)
    parser.add_argument("--path", required=True)
    args = parser.parse_args()

    spec = args.version_range.strip() or declared_range(Path(args.manifest), args.app_id)
    dest = Path(args.path)
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        fail(f"destination {dest} exists and is not an empty directory")

    shared = registry_verify.load_shared_checks()
    index = registry_verify.resolve_registry_index_url(ENV_NAME, shared, args.api_version)
    doc = registry_verify.fetch_signed_list(ENV_NAME, shared, args.channel, args.api_version)
    if doc.get("api_version") != args.api_version:
        fail(f"signed list api_version {doc.get('api_version')} != {args.api_version}")
    entry = pick_release(doc, args.app_id, spec, args.api_version)
    version, sha = entry["app_version"], entry.get("sha")
    if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        fail(f"listing of {args.app_id} {version} has no valid source commit")
    meta_raw = (doc.get("tarballs") or {}).get(f"{args.app_id}@{sha}")
    if meta_raw is None:
        fail(f"signed list has no tarball metadata for {args.app_id}@{sha}")
    meta = decode("RegistryTarballMeta", meta_raw, CALLER, tree=args.api_version >= 6)
    if not 0 < meta["size"] <= MAX_TARBALL_BYTES:
        fail(f"signed tarball size {meta['size']} is out of bounds")

    url = f"{index}/tarballs/{args.app_id}/{sha}.tar.gz"
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="app-dependency-") as tmp:
        archive = Path(tmp) / "release.tar.gz"
        download(url, meta["size"], meta["sha256"], archive, shared)
        extract(archive, dest)

    try:
        manifest = json.loads((dest / "lastdb-app.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"release tarball has no readable lastdb-app.json: {exc}")
    if manifest.get("app_api_version") != args.api_version:
        fail("release manifest app API differs from the signed list")
    if manifest.get("app_id") != args.app_id or manifest.get("version") != version:
        fail(f"release manifest names {manifest.get('app_id')} {manifest.get('version')}, "
             f"the signed list names {args.app_id} {version}")

    resolved = dest.resolve()
    print(f"{args.app_id} {version} ({sha}) from the {args.channel} registry list, range {spec!r}, in {resolved}")
    write_github("GITHUB_OUTPUT", [
        f"version={version}",
        f"sha={sha}",
        f"sha256={meta['sha256']}",
        f"range={spec}",
        f"path={resolved}",
        f"source={entry.get('source', '')}",
    ])
    write_github("GITHUB_STEP_SUMMARY", [
        f"App dependency `{args.app_id}`: `{version}` (`{sha}`) from the PROD `{args.channel}` "
        f"App Registry list, range `{spec}`, tarball sha256 `{meta['sha256']}`.",
        "",
    ])


if __name__ == "__main__":
    main()
