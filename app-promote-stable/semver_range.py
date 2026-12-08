#!/usr/bin/env python3
"""SemVer parsing and range matching for LastDB app dependency checks."""

from __future__ import annotations

import re

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
PARTIAL_RE = re.compile(
    r"^[v=]?(0|[1-9]\d*|x|X|\*)(?:\.(0|[1-9]\d*|x|X|\*)(?:\.(0|[1-9]\d*|x|X|\*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?)?)?$"
)
COMPARATOR_RE = re.compile(r"^(>=|<=|>|<|=|\^|~)?\s*(.+)$")


def parse_semver(raw: str) -> tuple[int, int, int, tuple[int | str, ...]] | None:
    match = SEMVER_RE.fullmatch(raw.strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre_raw = match.group(4)
    if not pre_raw:
        return (major, minor, patch, ())
    pre = tuple(int(part) if part.isdigit() else part for part in pre_raw.split("."))
    return (major, minor, patch, pre)


def cmp_semver(
    left: tuple[int, int, int, tuple[int | str, ...]],
    right: tuple[int, int, int, tuple[int | str, ...]],
) -> int:
    if left[:3] != right[:3]:
        return -1 if left[:3] < right[:3] else 1
    lpre, rpre = left[3], right[3]
    if not lpre and not rpre:
        return 0
    if not lpre:
        return 1
    if not rpre:
        return -1
    for lpart, rpart in zip(lpre, rpre):
        if lpart == rpart:
            continue
        if isinstance(lpart, int) and isinstance(rpart, int):
            return -1 if lpart < rpart else 1
        if isinstance(lpart, int):
            return -1
        if isinstance(rpart, int):
            return 1
        return -1 if lpart < rpart else 1
    if len(lpre) == len(rpre):
        return 0
    return -1 if len(lpre) < len(rpre) else 1


def parse_partial(token: str) -> tuple[int | None, int | None, int | None, tuple[int | str, ...]]:
    match = PARTIAL_RE.fullmatch(token.strip())
    if not match:
        raise ValueError(f"unsupported SemVer comparator token: {token!r}")
    parts: list[int | None] = []
    for grp in match.groups()[:3]:
        if grp is None or grp in ("*", "x", "X"):
            parts.append(None)
        else:
            parts.append(int(grp))
    pre_raw = match.group(4)
    pre = tuple(int(p) if p.isdigit() else p for p in pre_raw.split(".")) if pre_raw else ()
    return parts[0], parts[1], parts[2], pre


def expand_comparator(token: str) -> list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]]:
    if token in ("*", "x", "X"):
        return [(">=", (0, 0, 0, ()))]
    match = COMPARATOR_RE.fullmatch(token.strip())
    if not match:
        raise ValueError(f"unsupported SemVer comparator: {token!r}")
    op = match.group(1) or "="
    major, minor, patch, pre = parse_partial(match.group(2))

    if major is None:
        return [(">=", (0, 0, 0, ()))]

    if op == "^":
        low = (major, minor or 0, patch or 0, pre)
        if major > 0:
            high = (major + 1, 0, 0, (0,))
        elif minor is None:
            high = (1, 0, 0, (0,))
        elif minor > 0:
            high = (0, minor + 1, 0, (0,))
        elif patch is None:
            high = (0, 1, 0, (0,))
        else:
            high = (0, 0, patch + 1, (0,))
        return [(">=", low), ("<", high)]

    if op == "~":
        low = (major, minor or 0, patch or 0, pre)
        high = (major + 1, 0, 0, (0,)) if minor is None else (major, minor + 1, 0, (0,))
        return [(">=", low), ("<", high)]

    if op == "=":
        if minor is None:
            return [(">=", (major, 0, 0, ())), ("<", (major + 1, 0, 0, (0,)))]
        if patch is None:
            return [(">=", (major, minor, 0, ())), ("<", (major, minor + 1, 0, (0,)))]
        return [("=", (major, minor, patch, pre))]

    if op == ">=":
        return [(">=", (major, minor or 0, patch or 0, pre))]
    if op == "<":
        return [("<", (major, minor or 0, patch or 0, pre))]
    if op == "<=":
        if minor is None:
            return [("<", (major + 1, 0, 0, (0,)))]
        if patch is None:
            return [("<", (major, minor + 1, 0, (0,)))]
        return [("<=", (major, minor, patch, pre))]
    if op == ">":
        if minor is None:
            return [(">=", (major + 1, 0, 0, ()))]
        if patch is None:
            return [(">=", (major, minor + 1, 0, ()))]
        return [(">", (major, minor, patch, pre))]

    raise ValueError(f"unsupported SemVer operator: {op!r}")


def parse_clause(clause: str) -> list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]]:
    text = clause.strip()
    if not text or text in ("*", "x", "X"):
        return [(">=", (0, 0, 0, ()))]
    hyphen = re.split(r"\s+-\s+", text)
    if len(hyphen) == 2:
        left_raw, right_raw = hyphen
        return expand_comparator(f">={left_raw.strip()}") + expand_comparator(f"<={right_raw.strip()}")
    if len(hyphen) > 2:
        raise ValueError(f"malformed SemVer hyphen range: {clause!r}")
    normalized = re.sub(r"(>=|<=|>|<|=|\^|~)\s+", r"\1", text)
    comparators: list[tuple[str, tuple[int, int, int, tuple[int | str, ...]]]] = []
    for token in normalized.split():
        comparators.extend(expand_comparator(token))
    return comparators


def semver_satisfies(version_str: str, spec_str: str) -> bool:
    cand = parse_semver(version_str)
    if cand is None:
        return False
    for clause in spec_str.split("||"):
        comparators = parse_clause(clause)
        if cand[3]:
            allowed_pre = any(bound[3] and bound[:3] == cand[:3] for _, bound in comparators)
            if not allowed_pre:
                continue
        matched = True
        for op, bound in comparators:
            diff = cmp_semver(cand, bound)
            if op == "=" and diff != 0:
                matched = False
                break
            if op == ">=" and diff < 0:
                matched = False
                break
            if op == ">" and diff <= 0:
                matched = False
                break
            if op == "<=" and diff > 0:
                matched = False
                break
            if op == "<" and diff >= 0:
                matched = False
                break
        if matched:
            return True
    return False
