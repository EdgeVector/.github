#!/usr/bin/env python3
"""Check CI, package sources and cross-repository operations against .ci-layer.toml.

Read tracked files only. No imports or execution from the repository being checked.
See README.md for roles, boundaries and limits of static detection.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

# Always load the helper from this pinned action, never from the caller's checkout.
_spec = importlib.util.spec_from_file_location("registry_inputs", Path(__file__).with_name("registry_inputs.py"))
registry_inputs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(registry_inputs)

CONFIG = ".ci-layer.toml"
LAYERS = ("library", "core", "cloud", "registry", "distribution", "app", "tool", "outside")
MAX_BYTES = 32_000_000
CI_PREFIXES = (".github/", "scripts/", "ci/", ".ci/")
CI_FILES = (".gitmodules", "Makefile", "Justfile", "Brewfile", "Dockerfile")
PACKAGES = {"package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
            "bun.lock", "Cargo.toml", "Cargo.lock", "pyproject.toml", "uv.lock", "Pipfile", "Pipfile.lock",
            "poetry.lock", "go.mod", "go.sum", "go.work", "Package.swift", "Package.resolved", "Gemfile",
            "Gemfile.lock", "Podfile", "Podfile.lock", "lastdb-app.json", "composer.json", "composer.lock"}
SKIP_DIRS = ("vendor/", "node_modules/", "dist/", "target/")
SKIP_SUFFIX = (".md", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".gz", ".tgz", ".zip", ".pdf")
EXCEPTION = re.compile(r"(?:^|\s)(?:#|//|<!--)\s*repo-layer-check-ok:\s*\S+")
COMMENT_START = re.compile(r"^\s*(#|//|\*|/\*|--\s|<!--)")
REPO_REF = re.compile(r"(?<![\w.-])(?<!orgs/)(?<!users/)EdgeVector/([a-z0-9_.-]+)", re.I)
SOURCE = re.compile(r"\brepository\s*:|(?:git|gh repo)\b.{0,70}\b(?:clone|fetch|submodule)\b|"
                    r"(?:github\.com[/:]edgevector/[\w.-]+\.git\b)|(?:/tarball/|/zipball/|/archive/)", re.I)
DISPATCH = re.compile(r"\bgh\s+workflow\s+run\b|/dispatches\b|create(?:Workflow|Repo)Dispatch", re.I)
DYNAMIC_GIT = re.compile(r"\bgit\b.{0,48}\b(?:clone|fetch)\b.*\b\w+_(?:source|repo_url)\b", re.I)
LIVE_APP = re.compile(r"\bapp\b[ '\" ,]+(?:review|search|install|publish|withdraw|promote|upgrade|list)\b")
LIVE_HOST = re.compile(r"https://(?:index|registry)(?:\.dev)?\.lastdb\.com(?:/|[\"'])", re.I)
LIVE_CLOUD = re.compile(r"\bcloud\b[ '\" ,]+(?:connect|payment|subscribe)\b")
MESSAGES = {
    "L0-config": "invalid layer policy or unreadable input",
    "L1-checkout": "undeclared source input or peer Git dependency",
    "L1-name": "repository is outside the declared dependencies",
    "L2-publisher": "a publication destination is not a build input",
    "L2-dispatch": "another repository owns its workflow triggers",
    "L2-app": "use an owned sample below the app layer or declare the signed app input in the app repository",
    "L2-live": "use a local signed contract here and run the live operation at its owner",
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
            if match:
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


def policy():
    if Path(CONFIG).is_symlink():
        raise ValueError("symlinked policy")
    data = parse_config(CONFIG)
    if data.get("layer") not in LAYERS:
        raise ValueError("missing or unknown layer")
    for key in ("depends_on", "publishes_to", "source_inputs", "registry_apps", "publication_paths", "release_paths"):
        values = data.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, str) and re.fullmatch(r"[\w./-]+", v) for v in values):
            raise ValueError(f"{key} must be a list of names or exact paths")
        if key.endswith("_paths"):
            data[key] = set(values)
        else:
            data[key] = {v.split("/")[-1].lower() for v in values}
    if data["registry_apps"] and data["layer"] not in ("app", "tool"):
        raise ValueError("only apps and tools may declare signed app inputs")
    if data["layer"] == "app":
        lines = read_lines("lastdb-app.json")
        if not lines:
            raise ValueError("missing or unreadable app manifest")
        manifest = json.loads("\n".join(lines))
        app_id = manifest.get("app_id")
        if not isinstance(app_id, str) or not registry_inputs.APP.fullmatch(app_id):
            raise ValueError("missing or invalid app_id")
        data["registry_apps"].add(app_id)
        deps = manifest.get("dependencies", {})
        if not isinstance(deps, dict):
            raise ValueError("app dependencies must be an object")
        data["registry_apps"].update(key.lower() for key in deps)
    if not data["source_inputs"] <= data["depends_on"]:
        raise ValueError("source_inputs must be declared lower dependencies")
    if data["publishes_to"] & data["depends_on"] or data["registry_apps"] & data["source_inputs"]:
        raise ValueError("incompatible dependency roles")
    return data


def service_access(line, layer):
    if layer not in ("core", "cloud") or line.lstrip().startswith(('name:', 'description:', "`", '"""')):
        return False
    if LIVE_HOST.search(line) and re.search(r"\b(?:curl|wget|fetch|urlopen|requests|get)\b", line):
        return True
    if (layer == "core" and LIVE_CLOUD.search(line) and re.search(r"--(?:dev|prod)\b", line)
            and "exited" not in line and "(`" not in line):
        return True
    if not LIVE_APP.search(line) or "--dry-run" in line or re.search(r'--index[ =\'",]+(?:/|str\(|\$|\w*index\b|Path\()', line):
        return False
    return bool(re.search(r"--env[= \"',]+prod\b", line) or
                (layer == "cloud" and re.search(r"--env[= \"',]+dev\b", line)) or
                (re.search(r"\blastdb\s+app\s+(?:search|review)\b", line) and "--env" not in line))


def classify(name, own, data, path, source, dispatch):
    if name == own:
        return None
    if dispatch:
        return "L2-dispatch"
    if name == ".github":
        return None
    if name in data["publishes_to"]:
        if not source and path in data["publication_paths"] | data["release_paths"]:
            return None
        return "L2-publisher"
    if source and (name in data["registry_apps"] or name not in data["source_inputs"]):
        return "L1-checkout"
    if name not in data["depends_on"]:
        return "L1-name"
    return None


def commands(lines, package):
    """Keep the first source location when a command uses shell continuations."""
    start, parts = 0, []
    for index, line in enumerate(lines):
        if not parts:
            start = index
        line = line.rstrip()
        if not package and line.endswith("\\"):
            parts.append(line[:-1])
            continue
        yield start, " ".join([*parts, line]) if parts else line
        parts.clear()
    if parts:
        yield start, " ".join(parts)


def package_source(line, ref):
    """Distinguish package scopes from source URLs and GitHub shorthand."""
    before = line[:ref.start()].lower()
    if before.endswith("@"):
        return False
    if re.search(r"(?:github(?:\.com[/:]|:)|codeload\.github\.com/|raw\.githubusercontent\.com/)$", before):
        return True
    # npm and Bun also accept owner/repo and owner/repo#rev.
    return not before or before[-1] in "\"' \t=:"


def scan(own, data):
    found = []
    app_files = {}
    for path in git("ls-files", "-z").split("\0"):
        if not path:
            continue
        file = Path(path)
        package = (file.name in PACKAGES or file.name.endswith(".lock") or
                   (file.name.startswith("requirements") and file.suffix == ".txt"))
        primary = path.startswith(CI_PREFIXES) or path in CI_FILES or package
        nested = "scripts" in file.parts and path.endswith(registry_inputs.SUFFIXES)
        if not primary and not nested:
            continue
        if any(part + "/" in SKIP_DIRS for part in file.parts) or path.endswith(SKIP_SUFFIX):
            continue
        lines = read_lines(path)
        if lines is None:
            if package or path == ".gitmodules" or path.startswith(".github/workflows/"):
                found.append(("L0-config", path, 1, "", "cannot inspect tracked input"))
            continue
        if path.endswith(".py") or file.name == "package.json":
            app_files[path] = lines
        elif path.endswith(registry_inputs.SUFFIXES) or path in CI_FILES:
            app_files[path] = [""] * len(lines)
            for index, line in commands(lines, package):
                if not COMMENT_START.match(line) and not excepted(lines, index):
                    app_files[path][index] = line
        if not primary:
            continue
        for index, line in commands(lines, package):
            if COMMENT_START.match(line) or (not package and excepted(lines, index)):
                continue
            parsed = line.replace(r"\/", "/")
            # A Homebrew owner/tap/formula triple is not an owner/repository pair.
            parsed = re.sub(r"(?<![\w./:])edgevector/([a-z0-9.-]+)/\1\b", "", parsed)
            dispatch = not package and DISPATCH.search(parsed)
            names = {}
            for match in REPO_REF.finditer(parsed):
                name = match[1].lower().rstrip(".").removesuffix(".git")
                source = package_source(parsed, match) if package else path == ".gitmodules" or bool(SOURCE.search(parsed))
                names[name] = names.get(name, False) or source
            for name, source in sorted(names.items()):
                rule = classify(name, own.lower(), data, path, source, dispatch)
                if rule:
                    found.append((rule, path, index + 1, name, "package input" if package else "repository reference"))
            if not package and not names:
                if DYNAMIC_GIT.search(parsed):
                    found.append(("L1-checkout", path, index + 1, "", "dynamic source URL"))
                if dispatch and re.search(r"/dispatches\b|--repo\b|(?:^|\s)-R\s", parsed) and not re.search(
                        r"\bGITHUB_REPOSITORY\b|github\.repository\b|context\.repo\b", parsed):
                    found.append(("L2-dispatch", path, index + 1, "", "unresolved dispatch target"))
            if LIVE_APP.search(parsed) and parsed.rstrip().endswith((",", "\\")) and index + 1 < len(lines):
                parsed += " " + lines[index + 1].strip()
            if not package and service_access(parsed, data["layer"]):
                found.append(("L2-live", path, index + 1, "", "hosted operation"))
    for finding in registry_inputs.findings(app_files, data):
        _, path, line, _, _ = finding
        if not path.endswith(".py") or not excepted(app_files[path], line - 1):
            found.append(finding)
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", default="", help="this repository's name (default: GITHUB_REPOSITORY or origin)")
    args = parser.parse_args()

    own = own_repo(args.repo)
    layer, allowed, findings = "", set(), []
    blocking = os.environ.get("REPO_LAYER_CHECK_FAIL", "").lower() == "true"
    try:
        data = policy()
        layer, allowed = data["layer"], data["depends_on"]
        if layer != "outside":
            findings = scan(own, data)
    except (ValueError, OSError, AttributeError) as error:
        findings.append(("L0-config", CONFIG, 1, "", str(error)))
    severity = "error" if blocking else "warning"
    for rule, path, number, name, text in findings:
        shown = text if len(text) <= 160 else text[:157] + "..."
        target = f"App {name}: " if rule == "L2-app" else f"EdgeVector/{name}: " if name else ""
        print(f"::{severity} file={path},line={number},title=repo-layer-check {rule}::{target}{MESSAGES[rule]}: {shown}".replace("\r", " "))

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
        out.append(("Blocking. " if blocking else "Warnings only. ") + ", ".join(f"{r}: {n}" for r, n in sorted(counts.items())) + "."
                   + (f" Inputs reached: {', '.join(names)}." if names else ""))
        out += ["", "| Rule | Input | File | Line | Matched |", "|---|---|---|---|---|"]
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
    return 1 if findings and blocking else 0


if __name__ == "__main__":
    sys.exit(main())
