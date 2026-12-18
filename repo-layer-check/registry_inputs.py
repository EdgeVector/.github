"""Identify signed app inputs at the caller without running any candidate code."""

from __future__ import annotations

import ast
import json
import re
import shlex
from collections import defaultdict
from pathlib import Path

LOCAL_PATH = "<local path>"
APP = re.compile(r"[a-z][a-z0-9-]{0,63}")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
EXPRESSION = re.compile(r"\$\{\{\s*(?:env|matrix|inputs)\.(\w+)\s*\}\}")
ARGUMENT = re.compile(r"(?:^|\s)(?:local\s+)?(\w+)=[\"']?\$\{?(\d+)\}?")
FUNCTION = re.compile(r"^\s*(?:function\s+)?([\w-]+)\s*\(\s*\)\s*\{")
REFERENCE = re.compile(r"[\w.-]+\.(?:ya?ml|sh|bash|py|m?js|ts)\b")
SUFFIXES = (".sh", ".bash", ".py", ".yml", ".yaml", ".js", ".mjs", ".ts")
APP_INPUT = re.compile(r"^\s*(?:app(?:[-_](?:id|name))?|registry[-_]app)\s*:\s*(.+)$")


def dispatch_only(lines):
    """Only an unambiguous, standalone workflow_dispatch can be a manual journey."""
    for i, line in enumerate(lines):
        start = re.match(r"""^['"]?on['"]?\s*:\s*(.*?)\s*$""", line)
        if not start:
            continue
        if start[1]:
            return bool(re.fullmatch(r"(?:workflow_dispatch|\[\s*workflow_dispatch\s*\])", start[1]))
        events = []
        for entry in lines[i + 1:]:
            if not entry.strip() or entry.lstrip().startswith("#"):
                continue
            if not entry.startswith(" "):
                break
            events.append((len(entry) - len(entry.lstrip()), entry.strip()))
        if events:
            indent = min(depth for depth, _ in events)
            return [name.split(":")[0] for depth, name in events if depth == indent] == ["workflow_dispatch"]
    return False


def manual_paths(files):
    """Stop exempting a manual-only chain as soon as an automated workflow reaches it."""
    by_name = defaultdict(set)
    manual, automated = set(), set()
    for path, lines in files.items():
        by_name[Path(path).name].add(path)
        if path.startswith(".github/workflows/"):
            (manual if dispatch_only(lines) else automated).add(path)

    def reachable(paths):
        pending = list(paths)
        while pending:
            path = pending.pop()
            for line in files[path]:
                # A site generator can read shell examples as documentation.
                if path.endswith((".js", ".mjs", ".ts")) and not re.search(
                        r"\b(?:(?:spawn|exec|execFile)(?:Sync)?|run|import|require)\b", line):
                    continue
                for key in REFERENCE.findall(line):
                    for target in by_name.get(key, set()) - paths:
                        pending.append(target)
                        paths.add(target)
        return paths

    if not manual:
        return set()
    return reachable(manual) - reachable(automated)


def python_commands(lines):
    """Read literal argv from Python lists, tuples and calls, excluding prose and docstrings."""
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return
    launchers = {"run", "execute", "system", "popen", "Popen", "call", "check_output", "check_call",
                 "getoutput", "getstatusoutput", "create_subprocess_shell"}
    names = defaultdict(set)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("subprocess", "asyncio", "os"):
            launchers.update(item.asname for item in node.names if item.asname and item.name in launchers)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value.value, str):
                    names[target.id].add(node.value.value)
    for node in ast.walk(tree):
        command = False
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in ("print", "debug", "info", "warning", "error"):
                continue
            command = name in launchers
            args = node.args
            if command and not args:
                args = [kw.value for kw in node.keywords if kw.arg in ("args", "cmd", "command")]
        elif isinstance(node, (ast.List, ast.Tuple)):
            args = node.elts
        else:
            continue
        words = []
        for arg in args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                words.append(arg.value)
            elif isinstance(arg, ast.Name):
                words.append(next(iter(names[arg.id])) if len(names[arg.id]) == 1 else "")
            elif (words and words[-1] == "--index" and isinstance(arg, ast.Call)
                  and isinstance(arg.func, ast.Name) and arg.func.id in ("str", "Path")
                  and arg.args and isinstance(arg.args[0], ast.Name) and arg.args[0].id.endswith("index")):
                # The signed contract jobs pass a local index directory as str(index).
                words.append(LOCAL_PATH)
            else:
                words.append("")
        yield node.lineno, words
        # Only a process launcher or a shell's -c treats a string as a command.
        if words and command and re.match(r"(?:\S*/)?lastdb\s", words[0]):
            yield node.lineno, split(words[0])
        if len(words) >= 3 and Path(words[0]).name in ("sh", "bash", "zsh") and words[1] in ("-c", "-lc"):
            yield node.lineno, split(words[2])


def javascript_commands(lines):
    """Match literal argv in calls and arrays, including continued argument lists."""
    names = {}
    literals = re.compile(r"""(?:const|let|var)\s+(\w+)\s*=\s*['"]([\w.-]+)['"]""")
    operation = re.compile(r"""['"](?:app|setup)['"]\s*,""")
    for i, line in enumerate(lines):
        for key, value in literals.findall(line):
            names[key] = value
        local = re.search(r"\b(?:const|let|var)\s+(\w+)\s*=\s*(?:path\.)?join\(", line)
        if local:
            names[local[1]] = LOCAL_PATH
        start = operation.search(line)
        if start and not line.lstrip().startswith("//"):
            words = []
            # Start at the subcommand so earlier arguments and closing brackets
            # do not become app IDs. A trailing comma continues the same argv.
            for number in range(i, len(lines)):
                part = (line[start.start():] if number == i else lines[number]).strip()
                if not part or part.startswith("//"):
                    continue
                if part.startswith(("]", ")")):
                    break
                part = re.split(r"\s+//", part, maxsplit=1)[0].rstrip()
                for arg in part.partition("]")[0].rstrip().rstrip(",").split(","):
                    literal = re.search(r"""['"]([^'"]+)['"]""", arg)
                    words.append(literal[1] if literal else names.get(arg.strip().rstrip("]);"), ""))
                if not part.endswith(",") or "]" in part:
                    break
            yield i + 1, inputs(words)
        for command in re.findall(r"""\b(?:exec|execSync)\(\s*['"`](lastdb\s+[^'"`]+)""", line):
            yield i + 1, inputs(split(command))


def package_commands(lines, functions):
    """The scripts map can contain a real app install even when the package has no Git inputs."""
    try:
        scripts = json.loads("\n".join(lines)).get("scripts", {})
    except (ValueError, AttributeError):
        return
    if isinstance(scripts, dict):
        for name, command in scripts.items():
            if isinstance(command, str):
                position = next((i for i, line in enumerate(lines, 1) if json.dumps(name) in line), 1)
                for _, names in shell_commands(command.splitlines(), functions):
                    yield position, names


def split(text):
    try:
        return shlex.split(text, comments=True)
    except ValueError:
        return []


def expand(word, values):
    variable = VARIABLE.fullmatch(word)
    if variable:
        return values.get(variable[1] or variable[2]) or [word]
    return [word]


def shell_commands(lines, functions):
    """Resolve simple assignments, command aliases, loop values and workflow inputs."""
    values, aliases = {}, {}
    action, with_indent = "", None
    for line_no, line in enumerate(lines, 1):
        line = EXPRESSION.sub(r"$\1", line)
        if not line.strip() or line.lstrip().startswith(("#", "//")):
            continue
        use = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)", line)
        if use:
            action, with_indent = use[1].strip("'\""), None
        if line.strip() == "with:" and action:
            with_indent = len(line) - len(line.lstrip())
        elif with_indent is not None and len(line) - len(line.lstrip()) <= with_indent:
            with_indent = None
        field = re.match(r"\s*([\w-]+):\s+(.+)", line)
        if field:
            if field[1] in ("description", "name"):
                continue
            if field[1] not in ("command", "run", "setup-command"):
                items = split(field[2].strip("[]").replace(",", " "))
                values[field[1]] = [v for item in items for v in expand(item, values)]
        if with_indent is not None and "github-app-token" not in action:
            app = APP_INPUT.match(line)
            if app:
                yield line_no, [v for word in split(app[1]) for v in expand(word, values)]
        for part in re.split(r"[;|&()]", re.split(r"\s+#", line, maxsplit=1)[0]):
            words = split(part)
            if not words:
                continue
            if words[0] == "alias":
                for word in words[1:]:
                    key, _, text = word.partition("=")
                    aliases[key] = split(text)
                continue
            if len(words) > 3 and words[0] == "for" and words[2] == "in":
                values[words[1]] = words[3:]
                continue
            if words[0] in ("run:", "command:", "setup-command:", "if", "then", "do", "local", "export"):
                key = words.pop(0)
                if key.endswith(":") and len(words) == 1:
                    words = split(words[0])
            while words and re.match(r"^\w+=", words[0]):
                key, text = words.pop(0).split("=", 1)
                values[key] = expand(text, values)
            if not words:
                continue
            if words[0] in aliases:
                words = aliases[words[0]] + words[1:]
            if not words or words[0] in ("echo", "printf", "name:", "description:"):
                continue
            call = words[1:] if words[0] in ("sh", "bash", "source", ".") else words
            targets = []
            if call:
                for pos in functions.get(Path(call[0]).name, ()):
                    if pos < len(call):
                        targets.append(call[pos])
            resolved = [expand(word, values) for word in words]
            targets.extend(inputs([v[0] if len(v) == 1 else w for v, w in zip(resolved, words)]))
            if targets:
                yield line_no, [v for word in targets for v in expand(word, values)]


def inputs(words):
    """Return app arguments to actual Registry operations, excluding local contracts."""
    if "--from-checkout" in words or "--dry-run" in words:
        return
    for i, word in enumerate(words):
        if word == "--index" and i + 1 < len(words):
            index = words[i + 1]
        elif word.startswith("--index="):
            index = word[8:]
        else:
            continue
        if index == LOCAL_PATH or index.startswith(("/", "./", "../", "$RUNNER_TEMP/", "${RUNNER_TEMP}/", "file:")):
            return
    for i, word in enumerate(words):
        if word == "setup":
            for j, flag in enumerate(words[i + 1:], i + 1):
                if flag == "--app" and j + 1 < len(words):
                    yield words[j + 1]
                elif flag.startswith("--app="):
                    yield flag[6:]
        if word == "app" and words[i + 1:i + 2] in (["install"], ["upgrade"]):
            skip = False
            for value in words[i + 2:]:
                if value.startswith((">", "<")):
                    break
                if skip:
                    skip = False
                elif value in ("--channel", "--env", "--index", "--exclude-app", "--accept-dependency-plan"):
                    skip = True
                elif not value.startswith("-"):
                    yield value


def helpers(path, lines):
    """Find shell functions and entry points forwarding an argument into an install."""
    script = Path(path).name if path.endswith((".sh", ".bash")) else ""
    current, params = script, {}
    for line in lines:
        function = FUNCTION.match(line)
        if function:
            current, params = function[1], {}
        if not current:
            continue
        if line.strip() == "}":
            current, params = script, {}
            continue
        for key, pos in ARGUMENT.findall(line):
            params[key] = int(pos)
        for arg in inputs(split(line)):
            variable = VARIABLE.fullmatch(arg)
            if variable:
                key = variable[1] or variable[2]
                position = int(key) if key.isdigit() else params.get(key)
                if position:
                    yield current, position


def findings(files, policy):
    """Report app IDs at the use site, including wrappers sourced from a different file."""
    manual = manual_paths(files) if policy["layer"] == "distribution" else set()
    functions = defaultdict(set)
    for path, lines in files.items():
        if path.endswith((".sh", ".bash", ".yml", ".yaml")):
            for name, position in helpers(path, lines):
                functions[name].add(position)
    found = set()
    for path, lines in files.items():
        if path in manual:
            continue
        if path.endswith((".yml", ".yaml")) and policy["layer"] != "app":
            for number, line in enumerate(lines, 1):
                if re.search(r"\buses:\s*['\"]?EdgeVector/\.github/app-stable-install@", line, re.I):
                    found.add(("L2-app", path, number, "", "signed app install must run in its app repository"))
        if path.endswith(".py"):
            commands = ((number, inputs(words)) for number, words in python_commands(lines))
        elif path.endswith((".mjs", ".js", ".ts")):
            commands = javascript_commands(lines)
        elif Path(path).name == "package.json":
            commands = package_commands(lines, functions)
        else:
            commands = shell_commands(lines, functions)
        for number, names in commands:
            for name in names:
                if APP.fullmatch(name):
                    if name not in policy["registry_apps"]:
                        found.add(("L2-app", path, number, name, "signed app input"))
                elif policy["layer"] not in ("app", "tool"):
                    found.add(("L2-app", path, number, "", "unresolved app argument below the app layer"))
    return found
