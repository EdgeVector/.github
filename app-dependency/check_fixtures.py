#!/usr/bin/env python3
"""Offline fixtures: empty and not-listed catalogues fail clearly (no live calls)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "app-promote-stable"), str(Path(__file__).resolve().parent)]

from lastdb_contract import decode  # noqa: E402
import fetch as app_fetch  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def expect_exit(label: str, fn, needle: str) -> None:
    try:
        fn()
    except SystemExit as exc:
        msg = str(exc)
        if needle not in msg:
            raise SystemExit(f"{label}: expected {needle!r} in {msg!r}") from None
        print(f"ok {label}: {msg}")
        return
    raise SystemExit(f"{label}: expected SystemExit containing {needle!r}")


def main() -> None:
    empty = decode("VersionedInterfaceListDoc", json.loads((FIX / "empty_list.json").read_text()), "fixture")
    expect_exit(
        "empty",
        lambda: app_fetch.pick_release(empty, "people", "^1.1.0", 2),
        "people not published on stable/api/2",
    )

    not_listed = decode(
        "VersionedInterfaceListDoc", json.loads((FIX / "not_listed.json").read_text()), "fixture"
    )
    expect_exit(
        "not-listed",
        lambda: app_fetch.pick_release(not_listed, "people", "^1.1.0", 2),
        "people not published on stable/api/2",
    )


if __name__ == "__main__":
    main()
