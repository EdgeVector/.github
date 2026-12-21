"""Check an authenticated native pair using its published home compatibility bounds."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import subprocess


def bounds(pair: Path) -> tuple[int, int]:
    output = subprocess.check_output(
        [str(pair.resolve(strict=True) / "lastdbd"), "--accepted-home-format"],
        stdin=subprocess.DEVNULL,
        text=True,
        timeout=30,
    )
    values = {}
    for line in output.splitlines():
        match = re.fullmatch(r"(format|min_reader)=([1-9][0-9]*)", line)
        if line.startswith(("format=", "min_reader=")) and not match:
            raise SystemExit("invalid native home compatibility bound")
        if match:
            if match[1] in values:
                raise SystemExit("duplicate native home compatibility bound")
            values[match[1]] = int(match[2])
    if "format" not in values:
        raise SystemExit("native binary omitted its home format")
    writer = values["format"]
    reader = values.get("min_reader", writer)
    if reader > writer:
        raise SystemExit("native binary declared invalid home compatibility bounds")
    return writer, reader


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    previous, previous_reader = bounds(args.previous)
    candidate, candidate_reader = bounds(args.candidate)
    if candidate < previous_reader or candidate_reader > previous:
        raise SystemExit("the signed releases require a separately approved home migration")
    print(
        f"Compatible signed pair: previous writer {previous}, reader {previous_reader}; "
        f"candidate writer {candidate}, reader {candidate_reader}."
    )


if __name__ == "__main__":
    main()
