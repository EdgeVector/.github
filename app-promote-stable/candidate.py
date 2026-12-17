"""Verify and install the native publisher's exact, pending Homebrew release on CI."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace

NATIVE = "EdgeVector/lastdb"
TAP = "EdgeVector/homebrew-lastdb"
NUMBER = r"(?:0|[1-9][0-9]*)"
FORMULAS = {"Formula/lastdb.rb", "Formula/folddb.rb"}


def require(ok, reason):
    if not ok:
        raise SystemExit(f"app-promote-stable: {reason}")


def candidate_version():
    version = os.environ.get("CANDIDATE_VERSION", "")
    if version:
        require(re.fullmatch(rf"{NUMBER}\.{NUMBER}\.{NUMBER}", version), "expected a numeric candidate version")
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        workflow = os.environ.get("GITHUB_WORKFLOW_REF", "")
        require(os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and os.environ.get("GITHUB_REF") == "refs/heads/main"
                and repo.startswith("EdgeVector/")
                and workflow.startswith(f"{repo}/.github/workflows/")
                and workflow.endswith("@refs/heads/main"),
                "a candidate requires an explicit main workflow dispatch")
    return version


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=300).strip()


def clone(repo, path):
    run("git", "clone", "--no-tags", "--no-checkout", "--filter=blob:none", "--single-branch",
        "--branch", "main", f"https://github.com/{repo}.git", str(path))


def tap_context(root, version):
    tap = root / "tap"
    clone(TAP, tap)
    branch, tag = "stable/" + version, "v" + version
    run("git", "fetch", "--no-tags", "origin", f"refs/heads/{branch}:refs/heads/{branch}",
        f"refs/tags/{tag}:refs/tags/{tag}", cwd=tap)
    commit, parent = run("git", "rev-list", "--parents", "-1", branch, cwd=tap).split()
    require(run("git", "rev-parse", "refs/tags/" + tag, cwd=tap) == parent, "tap parent tag differs")
    run("git", "merge-base", "--is-ancestor", parent, "origin/main", cwd=tap)
    paths = run("git", "diff", "--name-only", "-z", parent, commit, cwd=tap)
    require(set(paths.rstrip("\0").split("\0")) == FORMULAS, "unexpected changes on the formula branch")
    for path in FORMULAS:
        require(run("git", "ls-tree", commit, "--", path, cwd=tap).startswith("100644 blob "),
                "formula must be a regular file")
    message = run("git", "show", "-s", "--format=%B", commit, cwd=tap)
    fields = re.fullmatch(
        rf"Promote smoke-tested LastDB {re.escape(version)}\n\nLastDB-Publisher: v1\n"
        r"Source: ([a-f0-9]{40})\nValidation: (https://github\.com/EdgeVector/lastdb/actions/runs/([1-9][0-9]*))\n"
        r"Candidate: (\S+)", message)
    require(fields, "invalid tap publication metadata")
    source, url, run_id, candidate = fields.groups()
    require(candidate == f"stable-candidate-{version}-{source[:9]}-{run_id}", "candidate tag differs")
    run("git", "checkout", branch, cwd=tap)
    return SimpleNamespace(tap_root=tap, version=version, candidate=candidate, source=source,
                           validation_url=url, commit=commit)


def verified_manifest(root, args):
    # Identify the native verifier by main ancestry, the immutable tag AND the attested plan.
    native = root / "native"
    clone(NATIVE, native)
    run("git", "merge-base", "--is-ancestor", args.source, "origin/main", cwd=native)
    ref = "refs/tags/" + args.candidate
    require(run("git", "ls-remote", "origin", ref, cwd=native).split() == [args.source, ref],
            "the candidate tag must point to the exact native source")
    run("gh", "release", "download", args.candidate, "--repo", NATIVE,
        "--pattern", "stable-plan.json", "--dir", str(root))
    plan_path = root / "stable-plan.json"
    run("gh", "attestation", "verify", str(plan_path), "--repo", NATIVE,
        "--signer-workflow", NATIVE + "/.github/workflows/stable-release.yml",
        "--signer-digest", args.source, "--source-digest", args.source, "--source-ref", "refs/heads/main",
        "--deny-self-hosted-runners")
    plan = json.loads(plan_path.read_bytes())
    selected = {"source": args.source, "version": args.version, "run_url": args.validation_url}
    require(all(plan[k] == v for k, v in selected.items()) and plan["publish"] is True
            and plan["repository"] == NATIVE and plan["tag"] == "v" + args.version
            and plan["event_name"] in {"push", "workflow_dispatch", "schedule"}, "native plan differs")
    run("git", "checkout", "--detach", args.source, cwd=native)
    require(run("git", "rev-parse", "HEAD", cwd=native) == args.source, "native checkout differs")

    # Reuse only the receiver's read-only checks. It verifies every signed artifact, the
    # complete native run, current source gates, smoke proof, bundle and both formula templates.
    sys.path.insert(0, str(native / "scripts/release"))
    import stable_receive as receiver
    from stable_tap import api

    files = root / "assets"
    files.mkdir()
    receiver.download(args, files)
    verified, _, hashes, _ = receiver.verify(args, selected, files)
    require(verified == plan, "native release plan changed")
    release = api(f"repos/{TAP}/releases/tags/{plan['tag']}")
    marker = f"<!-- lastdb-stable:v1 source={args.source} version={args.version} -->"
    body = release["body"].splitlines()
    require(release["author"]["login"] == "github-actions[bot]" and release["draft"] is False
            and release["prerelease"] is True and release["tag_name"] == plan["tag"]
            and body[0] == marker and args.validation_url in body, "unrelated Homebrew prerelease")
    assets = release["assets"]
    require(len(assets) == len(hashes) and {row["name"] for row in assets} == set(hashes),
            "unexpected Homebrew prerelease assets")
    for row in assets:
        name = row["name"]
        require(row["state"] == "uploaded" and row["digest"] == "sha256:" + hashes[name]
                and row["size"] == (files / name).stat().st_size, "tap asset differs from native candidate")
    manifest = receiver.document(files / f"lastdb-{receiver.TARGET}.manifest.json")
    require(manifest["signing"] == "developer-id", "candidate lacks a Developer ID signature")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app-api-compat"))
    import compat

    api_version = compat.parse_app_api_from_version_rs((native / compat.VERSION_RS).read_text())
    return api_version, {row["name"]: row["sha256"] for row in manifest["binaries"]}


def check_pair(directory, hashes):
    for name in ("lastdb", "lastdbd"):
        path = directory / name
        require(path.is_file() and not path.is_symlink() and os.access(path, os.X_OK)
                and hashlib.sha256(path.read_bytes()).hexdigest() == hashes[name],
                f"Homebrew {name} differs from the verified release")


def install(args, hashes):
    from stable_plan import verify_signature

    # No GitHub or publisher credentials go to Homebrew, the formulas or the installed pair.
    os.environ.pop("GH_TOKEN", None)
    run("brew", "tap", "edgevector/lastdb", str(args.tap_root))
    installed_tap = Path(run("brew", "--repository", "edgevector/lastdb"))
    require(run("git", "rev-parse", "HEAD", cwd=installed_tap) == args.commit,
            "Homebrew selected a different tap commit")
    for path in FORMULAS:
        require((installed_tap / path).read_bytes() == (args.tap_root / path).read_bytes(),
                "Homebrew formula bytes differ")
    run("brew", "install", "edgevector/lastdb/lastdb")
    bindir = Path(run("brew", "--prefix", "lastdb")).resolve(strict=True) / "bin"
    check_pair(bindir, hashes)
    verify_signature(bindir, "developer-id")
    for name in hashes:
        require(run(str(bindir / name), "--version") == f"{name} {args.version}",
                f"installed {name} version differs")
    return bindir / "lastdb"


def main():
    version = candidate_version()
    require(version and platform.system() == "Darwin" and platform.machine() == "arm64",
            "candidate installation requires Apple silicon macOS")
    require(not os.environ.get("LASTDB_PUBLISH_KEY"), "unexpected publisher credentials")
    os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as directory:
        root = Path(directory)
        args = tap_context(root, version)
        app_api, hashes = verified_manifest(root, args)
        binary = install(args, hashes)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"lastdb={binary}\nversion={version}\napp_api_version={app_api}", file=output)
            for name, sha in hashes.items():
                print(f"{name}_sha256={sha}", file=output)
        print(f"Verified Homebrew {version} at {args.commit}, app API {app_api}, "
              f"native source {args.source}, {args.validation_url}")


if __name__ == "__main__":
    main()
