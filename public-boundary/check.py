#!/usr/bin/env python3
"""Enforce open/closed-source boundary and workflow supply-chain rules on public repos.

Reads tracked files and optional --base..--head diffs without executing candidate code.
Policy exemptions in .github/public-boundary-policy.json are loaded strictly from --base
so a candidate pull request cannot self-exempt new boundary leaks.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import PurePosixPath
import re
import subprocess
import sys

POLICY_PATH = ".github/public-boundary-policy.json"
INLINE_OK = re.compile(r"public-boundary-ok:\s*(\S.*)")
MAX_BYTES = 1_000_000
BINARY_SUFFIXES = (
    ".gz", ".tgz", ".tar", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".ico", ".pdf", ".woff", ".woff2", ".wasm", ".so", ".dylib", ".a", ".o",
    ".lock", ".lockb",
)
SKIP_PREFIXES = ("vendor/", "node_modules/", "dist/", "target/", ".git/")
PRODUCT_PREFIXES = ("src/", "crates/", "lib/", "bin/")

PRIVATE_OR_ARCHIVED_REPOS = frozenset({
    "Keepside_Desktop", "autoresearch-docstore", "canonical-samples", "code-atlas",
    "coderings", "configurations", "dashboard-hub", "demo-repository", "discovery",
    "dogfood-graph", "edgevector-website", "edgevectorlabs-website",
    "factory-graph", "fkanban", "fold", "fold_db", "fold_db_node", "fold_db_website",
    "fold_dev_node", "gbrain-brain", "homebrew-folddb", "host-ops", "kanban-factory",
    "last-stack", "lastdb-app-registry", "lastdb-core", "lastdb-disk", "lastdb-infra",
    "lastdb-nano", "lastdb-verifier", "lastdb-website", "lastdb-workspace", "lastgit", "laststore",
    "loom", "ops-terminal", "pack-v3-hs-20260905", "photos", "reconciler", "remote",
    "routines", "runner-smoke", "schema-infra", "search", "social",
    "state-machine", "state-machine-app", "test-permission-check-delete-me",
})

SIBLING_APP_IDS = (
    "brain|lastcorp|lastdb-browser|lastsecrets|lastseek|org|"
    "papercuts|people|schema-advisor|situations|vectorplace|remote|shipyard"
)

USES_RE = re.compile(
    r"""^\s*-?\s*uses:\s*["']?([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([^"'\s#]+)"""
)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TGZ_SDK_RE = re.compile(
    r"github\.com/EdgeVector/[^\"'\s]+/releases/download/[^\"'\s]*\.tgz"
)
DEV_ENDPOINT_RE = re.compile(
    "|".join([
        "kn2b" + "53tt1c",
        r"dev\.cloud\." + r"lastdb\.com",
        "lastdb-app-registry-" + "dev-",
        r"https?://(?:www\.)?" + "the" + r"lastdb\.com\b",
        r"https?://(?:www\.)?" + "lastdb" + r"\.io\b",
    ]),
    re.I,
)
USER_PATH_RE = re.compile(
    r"/Users/(?!Shared\b|runner\b|you\b|alice\b|bob\b|example\b|username\b|user\b)[A-Za-z0-9._-]{3,}"
)
GH_URL_RE = re.compile(r"https://(?:github\.com|api\.github\.com/repos)/EdgeVector/([A-Za-z0-9_.-]+)")
EDGEVECTOR_REF_RE = re.compile(r"\bEdgeVector/([A-Za-z0-9_.-]+)")
SIBLING_PATH_RE = re.compile(rf"lastdb-apps/(?:{SIBLING_APP_IDS})/")
# Internal process notes. A reader of a public repository cannot open the maintainers'
# private records and does not know their machines, so public text states the rule itself.
# The patterns are written so that this file does not match them.
NOTE_RECORD_KINDS = "decision|design|papercut|closeout|checkpoint|reference"
INTERNAL_NOTE_RES = (
    ("a maintainer's name", re.compile(r"\b" "To" r"m\b")),
    (
        "a private record id",
        re.compile(
            rf"(?<![\w-])(?:{NOTE_RECORD_KINDS})(?:-[A-Za-z0-9_]+)*?"
            r"(?:-20\d\d-\d\d-\d\d(?!\d)|-20\d{6}(?![\w-]))"
        ),
    ),
    ("a particular install", re.compile(r"\balpha\s+(?:install|user\b)", re.I)),
)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def resolve_commit(rev: str) -> str | None:
    if not rev:
        return None
    try:
        return git("rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()
    except subprocess.CalledProcessError:
        return None


def load_base_policy(base_sha: str | None) -> set[tuple[str, str]]:
    if not base_sha:
        return set()
    try:
        raw = git("show", f"{base_sha}:{POLICY_PATH}")
    except subprocess.CalledProcessError:
        return set()
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) - {"allow"}:
        raise ValueError(f"{POLICY_PATH} may only contain 'allow'")
    entries = data.get("allow", [])
    if not isinstance(entries, list):
        raise ValueError(f"{POLICY_PATH} 'allow' must be a list")
    allowed: set[tuple[str, str]] = set()
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"path", "rule", "reason"}:
            raise ValueError("each allow entry requires exact keys: path, rule, reason")
        p, r, reason = item["path"], item["rule"], item["reason"]
        if not all(isinstance(x, str) and x.strip() for x in (p, r, reason)):
            raise ValueError("allow path, rule, and reason must be non-empty strings")
        if p.startswith("/") or ".." in PurePosixPath(p).parts:
            raise ValueError("allow path must be a normalized relative path")
        allowed.add((p, r))
    return allowed


def tracked_files() -> list[str]:
    raw = git("ls-files", "-z")
    return [p for p in raw.decode("utf-8", "replace").split("\0") if p]


def read_lines(path: str) -> list[str] | None:
    if path.startswith(SKIP_PREFIXES) or path.lower().endswith(BINARY_SUFFIXES):
        return None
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


def inline_exempt(line: str) -> bool:
    m = INLINE_OK.search(line)
    return bool(m and m.group(1).strip())


def is_workflow_or_action(path: str) -> bool:
    if not path.endswith((".yml", ".yaml")):
        return False
    return (
        path.startswith(".github/workflows/")
        or path == "action.yml"
        or path == "action.yaml"
        or path.endswith("/action.yml")
        or path.endswith("/action.yaml")
    )


def scan_tree(allowed: set[tuple[str, str]], findings: list[str]) -> None:
    for path in tracked_files():
        lines = read_lines(path)
        if lines is None:
            continue

        if is_workflow_or_action(path):
            for idx, line in enumerate(lines):
                m = USES_RE.match(line)
                if not m:
                    continue
                target, aref = m.group(1), m.group(2)
                if not SHA_RE.match(aref) and (path, "unpinned-action") not in allowed:
                    findings.append(
                        f"{path}:{idx + 1}: [unpinned-action] pin {target}@{aref} to a 40-char commit SHA"
                    )
                if target == "actions/checkout" and (path, "checkout-persist-credentials") not in allowed:
                    indent = len(line) - len(line.lstrip())
                    block = [line]
                    if idx > 0:
                        block.append(lines[idx - 1])
                    for j in range(idx + 1, min(len(lines), idx + 20)):
                        lj = lines[j]
                        stripped = lj.lstrip()
                        if stripped.startswith("- ") and (len(lj) - len(stripped)) <= indent:
                            break
                        block.append(lj)
                    btxt = "\n".join(block)
                    if "persist-credentials: false" not in btxt and not any(inline_exempt(b) for b in block):
                        findings.append(
                            f"{path}:{idx + 1}: [checkout-persist-credentials] set persist-credentials: false on actions/checkout"
                        )

        if path.endswith("package.json") and (path, "tarball-sdk-dependency") not in allowed:
            for idx, line in enumerate(lines, 1):
                if TGZ_SDK_RE.search(line) and not inline_exempt(line):
                    findings.append(
                        f"{path}:{idx}: [tarball-sdk-dependency] depend on @lastdb/app-sdk from npm instead of a release .tgz URL"
                    )

        for idx, line in enumerate(lines, 1):
            if inline_exempt(line):
                continue
            if (path, "dev-cloud-endpoint") not in allowed and DEV_ENDPOINT_RE.search(line):
                findings.append(
                    f"{path}:{idx}: [dev-cloud-endpoint] remove hardcoded DEV endpoint or retired LastDB domain"
                )
            if (path, "developer-home-path") not in allowed and USER_PATH_RE.search(line):
                findings.append(
                    f"{path}:{idx}: [developer-home-path] remove hardcoded /Users/<developer> path"
                )
            if (path, "internal-process-note") not in allowed:
                for what, note_re in INTERNAL_NOTE_RES:
                    m_note = note_re.search(line)
                    if m_note:
                        findings.append(
                            f"{path}:{idx}: [internal-process-note] public text has {what} "
                            f"(`{m_note.group(0)}`); state the rule itself or point at a public doc"
                        )
            if (path, "private-repo-reference") not in allowed:
                for m_gh in GH_URL_RE.finditer(line):
                    slug = m_gh.group(1).removesuffix(".git")
                    if slug in PRIVATE_OR_ARCHIVED_REPOS:
                        findings.append(
                            f"{path}:{idx}: [private-repo-reference] public repo links private/archived EdgeVector/{slug}"
                        )


def scan_diff(base_sha: str | None, head_sha: str | None, allowed: set[tuple[str, str]], findings: list[str]) -> None:
    if not base_sha or not head_sha or base_sha == head_sha:
        return
    try:
        raw = git("diff", "--unified=0", "--no-color", "--diff-filter=ACMT", base_sha, head_sha)
    except subprocess.CalledProcessError:
        return
    cur_path: str | None = None
    cur_line = 0
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    for raw_line in raw.decode("utf-8", "replace").splitlines():
        if raw_line.startswith("+++ b/"):
            cur_path = raw_line[6:]
            continue
        if raw_line.startswith("+++ /dev/null"):
            cur_path = None
            continue
        m_hunk = hunk_re.match(raw_line)
        if m_hunk:
            cur_line = int(m_hunk.group(1)) - 1
            continue
        if not cur_path or cur_path.startswith(SKIP_PREFIXES) or cur_path.lower().endswith(BINARY_SUFFIXES):
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            cur_line += 1
            added = raw_line[1:]
            if inline_exempt(added):
                continue
            if (cur_path, "private-repo-reference") not in allowed:
                for m_ref in EDGEVECTOR_REF_RE.finditer(added):
                    slug = m_ref.group(1).removesuffix(".git").rstrip(".,;:)")
                    if slug in PRIVATE_OR_ARCHIVED_REPOS:
                        findings.append(
                            f"{cur_path}:{cur_line}: [private-repo-reference] added reference to private/archived EdgeVector/{slug}"
                        )
            if cur_path.startswith(PRODUCT_PREFIXES) and (cur_path, "hardcoded-sibling-app-path") not in allowed:
                if SIBLING_PATH_RE.search(added):
                    findings.append(
                        f"{cur_path}:{cur_line}: [hardcoded-sibling-app-path] resolve sibling apps dynamically via $LASTDB_APPS_ROOT receipts"
                    )
        elif not raw_line.startswith("-"):
            cur_line += 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--private", default="false")
    args = parser.parse_args()

    if str(args.private).strip().lower() in ("true", "1", "yes"):
        print("public-boundary: private repository; skipping public-only checks")
        return 0

    base_sha = resolve_commit(args.base)
    head_sha = resolve_commit(args.head)
    allowed = load_base_policy(base_sha)

    findings: list[str] = []
    scan_tree(allowed, findings)
    scan_diff(base_sha, head_sha, allowed, findings)

    if findings:
        seen = set()
        for item in findings:
            if item not in seen:
                seen.add(item)
                print(f"public-boundary: {item}", file=sys.stderr)
        return 1

    print("public-boundary: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
