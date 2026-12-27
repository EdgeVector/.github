#!/usr/bin/env python3
"""Report where an app repository breaks the app CI rules. Warnings only by default.

Reads tracked files with `git ls-files` in the current directory. It does not run
candidate code and prints no file content beyond the matched line.

Rules
  R1  Reach the node through the SDK or the `lastdb` command, never by hand:
        R1-path   a hand-built node path: folddb.sock, apps.sock, /.lastdb/data, data/app-grants.json
        R1-route  a raw node route (/api/..., /v1/...) in a CI script (.github/, scripts/, ci/)
        R1-error  matching on node error text ("alternate key filling")
  R2  Start a node with `lastdb dev`:
        R2-start  a workflow or CI script that starts lastdbd or downloads the nightly, in a file
                  that never says `lastdb dev`
  R3  Take the SDK as a dependency at a stated version:
        R3-pin    registry version and lock, or canonical Python generator and manifest
        R3-vendor a vendored SDK folder (vendor/lastdb-app-sdk) or a line that names it
  R4  A workflow can run from a branch:
        R4-trigger a workflow file with no pull_request, workflow_dispatch or workflow_call trigger
        R4-main    an `if:` that limits a job to main

Exception: put `app-ci-rules-ok: <reason>` in a comment on the line (or the line above).
A reason is required. A finding about a whole file (R4-trigger) or a whole folder (R3-vendor)
takes the exception line in the file itself (R4-trigger) or in a root file `.app-ci-rules`
(R3-vendor), so a repo can state it once.

Exit status is 0 unless APP_CI_RULES_FAIL=true and something was found.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import sdk

MAX_BYTES = 1_000_000
SKIP_DIRS = ("vendor/", "node_modules/", "dist/", "target/", ".git/")
SKIP_SUFFIX = (".md", ".lock", ".lockb", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".woff", ".woff2", ".gz", ".tgz", ".zip", ".pdf", ".map")
SKIP_NAMES = ("package-lock.json", "bun.lock", "Cargo.lock", "yarn.lock", "pnpm-lock.yaml")
CI_DIRS = (".github/", "scripts/", "ci/", ".ci/")
EXCEPTION = re.compile(r"app-ci-rules-ok:\s*(\S.*)?")
COMMENT_START = re.compile(r"^\s*(#|//|\*|/\*|--|<!--)")

NODE_PATH = re.compile(r"folddb\.sock|apps\.sock|/\.lastdb/data|data/app-grants\.json")
NODE_ROUTE = re.compile(r"""["'`\s(=]/(?:api/(?:version|status|schemas?|apps|db|system|ops|databases|backup|app|health)\b|v1/(?:read|write|x/)|health\b)""")
ERROR_TEXT = re.compile(r"alternate key filling", re.I)
START_NODE = re.compile(r"\blastdbd\b|lastdb-aarch64-apple-darwin|EdgeVector/\.github/lastdb-node|releases/download/nightly|gh release download[^\n]*nightly|nightly-\*")
MAIN_GUARD = re.compile(r"github\.ref\s*==\s*'refs/heads/main'|github\.ref_name\s*==\s*'main'")
BRANCH_TRIGGER = re.compile(r"\b(pull_request|workflow_dispatch|workflow_call)\b")

MESSAGES = {
    "R1-path": "hand-built node path; find the node through the SDK or `lastdb status --json` (key `socket`)",
    "R1-route": "raw node route in a CI script; use the SDK or a `lastdb` command",
    "R1-error": "matches node error text; use the typed error of the SDK",
    "R2-start": "starts lastdbd or downloads the nightly without `lastdb dev`; start the node with `lastdb dev up`",
    "R3-pin": "declare the published SDK and commit its matching lock or pinned Python generator",
    "R1-transport": "use the app SDK or the LastDB CLI for node operations",
    "R3-vendor": "vendored SDK; depend on @lastdb/app-sdk (or the Rust crate) at a stated version",
    "R4-trigger": "workflow has no pull_request, workflow_dispatch or workflow_call trigger, so a branch cannot run it",
    "R4-main": "job limited to main; a branch cannot run it (add a workflow_dispatch path, or say why)",
}


def tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"])
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def read_text(path: str) -> list[str] | None:
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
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


def has_exception_line(lines: list[str]) -> bool:
    return any((m := EXCEPTION.search(line)) and m.group(1) for line in lines)


def generated_socket(path, lines):
    """Return the index of the SDK contract's socket constant, never a use of it."""
    if os.path.basename(path) != "lastdb_app_python.py" or not lines or os.path.islink(path):
        return None
    generator = "scripts/ci/python_sdk_gen.py"
    if lines[0] != f"# GENERATED by {generator} from the App API OpenAPI snapshot.":
        return None
    descriptor = "lastdb-python-sdk.json"
    if os.path.islink(descriptor):
        return None
    try:
        pin = json.loads("\n".join(read_text(descriptor) or []))
        if (not isinstance(pin, dict) or pin.get("generator") != generator or pin.get("output") != path
                or pin.get("source") != "https://github.com/EdgeVector/lastdb.git"
                or type(pin.get("app_api_version")) is not int
                or not re.fullmatch("[0-9a-f]{40}", str(pin.get("revision", "")))):
            return None
        start = lines.index("SOCKET_RULE = {'app_env': 'LASTDB_APP',")
        if (start > 0 and lines[start - 1] == f"APP_API_VERSION = {pin.get('app_api_version')}"
                and lines[start + 1] == " 'app_socket': 'apps.sock',"):
            return start + 1
    except (ValueError, IndexError):
        pass
    return None


def stable_download_only(lines, index):
    """A pinned, stable-only download with explicit start=false does not start the daemon."""
    step = re.fullmatch(r"( *)(- )?uses: +EdgeVector/\.github/lastdb-node@[0-9a-f]{40} *", lines[index])
    if not step:
        return False
    indent = len(step[1]) + len(step[2] or "")
    if index + 1 >= len(lines) or lines[index + 1].rstrip() != " " * indent + "with:":
        return False
    values = {}
    for line in lines[index + 2:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(line) - len(line.lstrip()) <= indent:
            break
        field = re.fullmatch(r"  ([a-z-]+): +(.+)", line[indent:])
        if not field or field[1] in values:
            return False
        values[field[1]] = field[2].strip()
    return values.get("channel") == "stable" and values.get("start") in ("false", "'false'", '"false"')


def main() -> int:
    findings: list[tuple[str, str, int, str]] = []  # rule, file, line, text
    files = tracked_files()
    root_exceptions = read_text(".app-ci-rules") or []

    report, generated = None, None
    if sdk.MANIFEST in files:
        try:
            report, generated = sdk.inspect_app(files, sdk.tracked_text(set(files)))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as err:
            # Do not echo attacker-controlled values from a manifest or lock.
            detail = str(err) if type(err) is ValueError else "check SDK inputs, manifest and declared skill paths"
            findings.append(("R3-pin", sdk.MANIFEST, 1, detail))

    # R3: vendored SDK folder.
    vendored = sorted(f for f in files if sdk.VENDOR.search(f) or re.match(r"vendor/[^/]*lastdb[^/]*sdk[^/]*/", f) or f.startswith("vendor/lastdb-app-sdk/"))
    if vendored and not has_exception_line(root_exceptions):
        folder = "/".join(vendored[0].split("/")[:2])
        manifest = next((f for f in vendored if f.endswith("/package.json")), vendored[0])
        findings.append(("R3-vendor", manifest, 1, f"{folder}/ holds a copied SDK ({len(vendored)} tracked files)"))

    for path in files:
        if path.startswith(SKIP_DIRS) or path.endswith(SKIP_SUFFIX) or os.path.basename(path) in SKIP_NAMES:
            continue
        if path.startswith("app-ci-rules/") or path == ".app-ci-rules":
            continue
        lines = read_text(path)
        if lines is None:
            continue
        if report:
            findings.extend(sdk.source_findings(path, lines, report["sdks"], generated, excepted))
        in_ci = path.startswith(CI_DIRS)
        is_workflow = path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml"))
        has_dev = any("lastdb dev" in line for line in lines)
        socket_constant = generated_socket(path, lines)

        for number, line in enumerate(lines, 1):
            if COMMENT_START.match(line) or excepted(lines, number - 1):
                continue
            if NODE_PATH.search(line) and number - 1 != socket_constant:
                findings.append(("R1-path", path, number, line.strip()))
            if "vendor/lastdb-app-sdk" in line:
                findings.append(("R3-vendor", path, number, line.strip()))
            if in_ci and NODE_ROUTE.search(line):
                findings.append(("R1-route", path, number, line.strip()))
            if ERROR_TEXT.search(line):
                findings.append(("R1-error", path, number, line.strip()))
            if in_ci and not has_dev and START_NODE.search(line):
                executable_check = line.strip() == 'test -x "$LASTDB_BIN/lastdbd"'
                if not executable_check and not (is_workflow and stable_download_only(lines, number - 1)):
                    findings.append(("R2-start", path, number, line.strip()))
            if is_workflow and MAIN_GUARD.search(line):
                findings.append(("R4-main", path, number, line.strip()))

        if is_workflow and not has_exception_line(lines):
            start = next((i for i, l in enumerate(lines) if re.match(r"""^(on|"on"|'on')\s*:""", l)), None)
            if start is not None:
                block = [lines[start]]
                for l in lines[start + 1:]:
                    if l and not l[0].isspace() and not l.startswith("#"):
                        break
                    block.append(l)
                if not BRANCH_TRIGGER.search("\n".join(block)):
                    findings.append(("R4-trigger", path, start + 1, lines[start].strip()))

    blocking = os.environ.get("APP_CI_RULES_FAIL", "").lower() == "true"
    severity = "error" if blocking else "warning"
    findings.sort(key=lambda f: (f[0], f[1], f[2]))
    for rule, path, number, text in findings:
        shown = text if len(text) <= 160 else text[:157] + "..."
        print(f"::{severity} file={path},line={number},title=app-ci-rules {rule}::{MESSAGES[rule]}: {shown}".replace("\r", " "))

    lines_out = ["## app-ci-rules", ""]
    if not findings:
        lines_out.append("No findings.")
    else:
        counts: dict[str, int] = {}
        for rule, *_ in findings:
            counts[rule] = counts.get(rule, 0) + 1
        lines_out.append(("Blocking. " if blocking else "Warnings only. ") + ", ".join(f"{rule}: {n}" for rule, n in sorted(counts.items())) + ".")
        lines_out += ["", "| Rule | File | Line | Matched |", "|---|---|---|---|"]
        for rule, path, number, text in findings[:200]:
            cell = text.replace("|", "\\|").replace("`", "'")
            cell = cell if len(cell) <= 100 else cell[:97] + "..."
            lines_out.append(f"| {rule} | `{path}` | {number} | `{cell}` |")
        if len(findings) > 200:
            lines_out.append(f"\n{len(findings) - 200} more findings are in the annotations only.")
        lines_out += ["", "Exception: add `app-ci-rules-ok: <reason>` in a comment on the line or the line above."]
    if report:
        report["findings"] = len(findings)
        lines_out += ["", "### SDK source inventory", "", "```json", json.dumps(report, sort_keys=True), "```"]
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a") as handle:
                print("sdk-inventory=" + json.dumps(report, sort_keys=True), file=handle)
    text_out = "\n".join(lines_out)
    print(text_out)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as handle:
            handle.write(text_out + "\n")

    return 1 if findings and blocking else 0


if __name__ == "__main__":
    sys.exit(main())
