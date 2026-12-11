#!/usr/bin/env python3
"""Report where a repository's CI reaches up the layer hierarchy. Warnings only by default.

The rule (Tom, 2026-12-11, decision-2026-12-11-ci-checks-point-down-layer-hierarchy):
CI checks point down only. A repository's CI may install released versions of the
repositories it builds on. It never checks out, clones, runs or names a repository
above it, and an app never checks out another app (it installs the other app's
App Registry release instead).

Each repository states its own place in `.ci-layer.toml` at its root:

    layer = "cloud"            # core | cloud | distribution | app | tool | library | outside
    depends_on = ["lastdb"]    # the EdgeVector repositories below this one that CI may use
    publishes_to = []          # repositories this one's release writes its own artifacts to

There is no central map: a public repository cannot name private ones, and the
repositories above a layer are not that layer's business. Every `EdgeVector/<repo>`
named in a CI file (`.github/`, `scripts/`, `ci/`, `.ci/`, `.gitmodules`) must be the
repository itself, `EdgeVector/.github` (the shared CI library) or a name in
`depends_on` or `publishes_to`. `publishes_to` is for a release that writes this
repository's own build into a distribution repository (for example a Homebrew tap); it
does not license tests of that repository. Anything else is a finding. A repository with `layer = "outside"` sits
outside the product stack and is not scanned.

Rules
  L0-config    `.ci-layer.toml` is missing, does not parse, or has an unknown layer
  L1-checkout  a checkout, clone or submodule of a repository not in depends_on
  L1-name      any other mention of a repository not in depends_on

Exception: put `repo-layer-check-ok: <reason>` in a comment on the line or the line
above. A reason is required.

Reads tracked files with `git ls-files`; runs no candidate code. Exit status is 0
unless REPO_LAYER_CHECK_FAIL=true and something was found.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

CONFIG = ".ci-layer.toml"
LAYERS = ("library", "core", "cloud", "distribution", "app", "tool", "outside")
MAX_BYTES = 1_000_000
CI_PREFIXES = (".github/", "scripts/", "ci/", ".ci/")
CI_FILES = (".gitmodules",)
SKIP_DIRS = ("vendor/", "node_modules/", "dist/", "target/")
SKIP_SUFFIX = (".md", ".lock", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".gz", ".tgz", ".zip", ".pdf")
EXCEPTION = re.compile(r"repo-layer-check-ok:\s*(\S.*)?")
COMMENT_START = re.compile(r"^\s*(#|//|\*|/\*|--|<!--)")
# Case-sensitive on purpose: `edgevector/lastdb/lastdb` is a Homebrew tap, not a repository.
# `orgs/EdgeVector/...` and `users/EdgeVector/...` are org-level API paths, not repositories.
REPO_REF = re.compile(r"(?<![A-Za-z0-9_.-])(?<!orgs/)(?<!users/)EdgeVector/([A-Za-z0-9_.-]+)")
CHECKOUT = re.compile(r"^\s*-?\s*repository:|git\s+clone|git\s+submodule|^\s*url\s*=\s*\S*github\.com|gh\s+repo\s+clone|github\.com/EdgeVector/[A-Za-z0-9_.-]+\.git\b")

MESSAGES = {
    "L0-config": "state this repository's layer and the repositories below it in .ci-layer.toml",
    "L1-checkout": "checks out a repository that is not below this one; test against its released version, or (another app) its App Registry release",
    "L1-name": "names a repository that is not below this one; a lower layer proves itself with its own contract and sample consumer",
}


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args]).decode("utf-8", "replace")


def own_repo(explicit: str) -> str:
    if explicit:
        return explicit.split("/")[-1]
    env = os.environ.get("GITHUB_REPOSITORY", "")
    if env:
        return env.split("/")[-1]
    try:
        url = git("config", "--get", "remote.origin.url").strip()
    except subprocess.CalledProcessError:
        return ""
    return url.rstrip("/").split("/")[-1].removesuffix(".git")


def read_lines(path: str) -> list[str] | None:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace").splitlines()


def excepted(lines: list[str], index: int) -> bool:
    for i in (index, index - 1):
        if 0 <= i < len(lines):
            match = EXCEPTION.search(lines[i])
            if match and match.group(1):
                return True
    return False


def parse_config(path: str) -> dict:
    """Read the two keys. Uses tomllib when present, else a strict parser for this file's shape."""
    with open(path, "rb") as handle:
        raw = handle.read()
    if tomllib is not None:
        try:
            return tomllib.loads(raw.decode("utf-8"))
        except tomllib.TOMLDecodeError as err:
            raise ValueError(str(err)) from err
    text = re.sub(r"(?m)#.*$", "", raw.decode("utf-8"))
    data: dict = {}
    for match in re.finditer(r'(?ms)^\s*(\w+)\s*=\s*(".*?"|\[.*?\])', text):
        key, value = match.group(1), match.group(2)
        if value.startswith('"'):
            data[key] = value[1:-1]
        else:
            data[key] = re.findall(r'"([^"]*)"', value)
    return data


def load_config() -> tuple[str, set[str], str]:
    """Return (layer, depends_on, problem). problem is empty when the file is valid."""
    if not os.path.isfile(CONFIG):
        return "", set(), f"{CONFIG} is missing"
    try:
        data = parse_config(CONFIG)
    except (OSError, ValueError) as err:
        return "", set(), f"{CONFIG} does not parse: {err}"
    layer = data.get("layer", "")
    if layer not in LAYERS:
        return "", set(), f"layer = {layer!r} is not one of {', '.join(LAYERS)}"
    allowed: set[str] = set()
    for key in ("depends_on", "publishes_to"):
        names = data.get(key, [])
        if not isinstance(names, list) or not all(isinstance(d, str) for d in names):
            return layer, set(), f"{key} must be a list of repository names"
        allowed |= {d.split("/")[-1] for d in names}
    return layer, allowed, ""


def scan(own: str, allowed: set[str]) -> list[tuple[str, str, int, str, str]]:
    findings = []
    for path in git("ls-files", "-z").split("\0"):
        if not path or path == CONFIG:
            continue
        if not (path.startswith(CI_PREFIXES) or path in CI_FILES):
            continue
        if path.startswith(SKIP_DIRS) or path.endswith(SKIP_SUFFIX):
            continue
        lines = read_lines(path)
        if lines is None:
            continue
        for index, line in enumerate(lines):
            if COMMENT_START.match(line) or excepted(lines, index):
                continue
            seen = set()
            for match in REPO_REF.finditer(line):
                name = match.group(1).rstrip(".").removesuffix(".git")
                if not name or name.startswith(".github") or name == own or name in allowed or name in seen:
                    continue
                seen.add(name)
                rule = "L1-checkout" if CHECKOUT.search(line) else "L1-name"
                findings.append((rule, path, index + 1, name, line.strip()))
    findings.sort(key=lambda f: (f[0], f[1], f[2]))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", default="", help="this repository's name (default: GITHUB_REPOSITORY or origin)")
    args = parser.parse_args()

    own = own_repo(args.repo)
    layer, allowed, problem = load_config()
    findings: list[tuple[str, str, int, str, str]] = []
    if problem:
        findings.append(("L0-config", CONFIG, 1, "", problem))
    if layer != "outside":
        findings += scan(own, allowed)

    for rule, path, number, name, text in findings:
        shown = text if len(text) <= 160 else text[:157] + "..."
        target = f"EdgeVector/{name}: " if name else ""
        print(f"::warning file={path},line={number},title=repo-layer-check {rule}::{target}{MESSAGES[rule]}: {shown}".replace("\r", " "))

    out = ["## repo-layer-check", ""]
    out.append(f"Repository `{own or '?'}`, layer `{layer or '?'}`, may use: "
               + (", ".join(f"`{d}`" for d in sorted(allowed)) or "nothing") + ".")
    out.append("")
    if layer == "outside":
        out.append("Outside the product stack: not scanned.")
    if not findings:
        out.append("No findings.")
    else:
        counts: dict[str, int] = {}
        for rule, *_ in findings:
            counts[rule] = counts.get(rule, 0) + 1
        names = sorted({f[3] for f in findings if f[3]})
        out.append("Warnings only. " + ", ".join(f"{r}: {n}" for r, n in sorted(counts.items())) + "."
                   + (f" Repositories reached: {', '.join(names)}." if names else ""))
        out += ["", "| Rule | Repository | File | Line | Matched |", "|---|---|---|---|---|"]
        for rule, path, number, name, text in findings[:200]:
            cell = text.replace("|", "\\|").replace("`", "'")
            cell = cell if len(cell) <= 100 else cell[:97] + "..."
            out.append(f"| {rule} | {name or '-'} | `{path}` | {number} | `{cell}` |")
        if len(findings) > 200:
            out.append(f"\n{len(findings) - 200} more findings are in the annotations only.")
        out += ["", "Exception: add `repo-layer-check-ok: <reason>` in a comment on the line or the line above."]
    text_out = "\n".join(out)
    print(text_out)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as handle:
            handle.write(text_out + "\n")
    return 1 if findings and os.environ.get("REPO_LAYER_CHECK_FAIL", "").lower() == "true" else 0


if __name__ == "__main__":
    sys.exit(main())
