#!/usr/bin/env python3
"""Generate lastdb_contract/generated.py from openapi.subset.json (or rebuild the subset).

The subset is the $ref closure of LastDB OpenAPI component schemas used by the
shared app CI actions. Types are not hand-written: they come from
contracts/snapshots/lastdb-cloud.openapi.json and lastdb-owner-api.openapi.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pprint
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SUBSET = ROOT / "openapi.subset.json"
SOURCE = ROOT / "SOURCE.json"
GENERATED = ROOT / "generated.py"
RUNTIME = ROOT / "runtime.py"
ALLOWED = {
    "$ref", "type", "enum", "const", "nullable", "minimum", "maximum", "minLength",
    "maxLength", "pattern", "minItems", "maxItems", "uniqueItems", "items", "required",
    "properties", "additionalProperties", "minProperties", "maxProperties", "oneOf", "anyOf",
}
PROSE = {"description", "title", "default", "examples"}
SCHEMA_PREFIX = "#/components/schemas/"
ROOTS = (
    ("cloud", "PublishAppResponse"),
    ("cloud", "OwnerAppResponse"),
    ("cloud", "SignedInterfaceListEnvelope"),
    ("cloud", "VersionedInterfaceListDoc"),
    ("cloud", "VersionedInterfaceListEntry"),
    ("cloud", "RegistryTarballMeta"),
    ("owner", "AppPublishJson"),
)


def fail(message: str) -> None:
    raise SystemExit(f"lastdb_contract: {message}")


def strip(schema, where: str):
    if isinstance(schema, bool):
        return schema
    if not isinstance(schema, dict):
        fail(f"{where}: schema is not an object")
    out = {}
    for key, value in schema.items():
        if key in PROSE or key.startswith("x-"):
            continue
        if key not in ALLOWED:
            fail(f"{where}: unsupported keyword {key}")
        if key == "$ref":
            if not isinstance(value, str) or not value.startswith(SCHEMA_PREFIX):
                fail(f"{where}: $ref is not a component schema: {value!r}")
            if "/" in value[len(SCHEMA_PREFIX):]:
                fail(f"{where}: nested $ref path not allowed: {value!r}")
            out[key] = value
        elif key == "properties":
            out[key] = {name: strip(sub, f"{where}.{name}") for name, sub in value.items()}
        elif key in ("items", "additionalProperties"):
            out[key] = strip(value, f"{where}/{key}")
        elif key in ("oneOf", "anyOf"):
            out[key] = [strip(sub, f"{where}/{key}/{i}") for i, sub in enumerate(value)]
        else:
            out[key] = value
    return out


def walk(schema, bag: dict, source_name: str, source: dict) -> None:
    if isinstance(schema, bool) or not isinstance(schema, dict):
        return
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith(SCHEMA_PREFIX):
        name = ref[len(SCHEMA_PREFIX):]
        key = (source_name, name)
        if key in bag:
            return
        if name not in source:
            fail(f"missing {source_name} schema {name}")
        bag[key] = source[name]
        walk(source[name], bag, source_name, source)
        return
    for key, value in schema.items():
        if key == "properties":
            for sub in value.values():
                walk(sub, bag, source_name, source)
        elif key in ("items", "additionalProperties"):
            walk(value, bag, source_name, source)
        elif key in ("oneOf", "anyOf", "allOf"):
            for sub in value:
                walk(sub, bag, source_name, source)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rebuild_subset(lastdb_root: Path) -> dict:
    cloud_path = lastdb_root / "contracts/snapshots/lastdb-cloud.openapi.json"
    owner_path = lastdb_root / "contracts/snapshots/lastdb-owner-api.openapi.json"
    for path in (cloud_path, owner_path):
        if not path.is_file():
            fail(f"missing {path}")
    cloud = json.loads(cloud_path.read_text(encoding="utf-8"))
    owner = json.loads(owner_path.read_text(encoding="utf-8"))
    cloud_s = (cloud.get("components") or {}).get("schemas") or {}
    owner_s = (owner.get("components") or {}).get("schemas") or {}
    bag: dict = {}
    for source_name, root in ROOTS:
        source = cloud_s if source_name == "cloud" else owner_s
        walk({"$ref": f"{SCHEMA_PREFIX}{root}"}, bag, source_name, source)
    schemas = {}
    for (_src, name), schema in bag.items():
        if name in schemas and schemas[name] != schema:
            fail(f"schema collision on {name}")
        schemas[name] = schema
    commit = os.environ.get("LASTDB_COMMIT", "").strip()
    if not commit:
        head = lastdb_root / ".git/HEAD"
        if head.is_file():
            raw = head.read_text(encoding="utf-8").strip()
            if raw.startswith("ref:"):
                ref = lastdb_root / ".git" / raw.split(" ", 1)[1]
                commit = ref.read_text(encoding="utf-8").strip() if ref.is_file() else ""
            else:
                commit = raw
    source_doc = {
        "lastdb_commit": commit or "unknown",
        "snapshots": {
            "contracts/snapshots/lastdb-cloud.openapi.json": sha256_file(cloud_path),
            "contracts/snapshots/lastdb-owner-api.openapi.json": sha256_file(owner_path),
        },
        "roots": [name for _src, name in ROOTS],
        "note": (
            "openapi.subset.json is the $ref closure of roots from those lastdb OpenAPI "
            "snapshots. regenerate with generate.py --from-lastdb <checkout>."
        ),
    }
    SOURCE.write_text(json.dumps(source_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    subset = {
        "openapi": "3.0.3",
        "info": {
            "title": "EdgeVector/.github lastdb contract subset",
            "version": str((cloud.get("info") or {}).get("version") or ""),
            "x-lastdb-commit": source_doc["lastdb_commit"],
            "x-lastdb-cloud-openapi-sha256": source_doc["snapshots"][
                "contracts/snapshots/lastdb-cloud.openapi.json"
            ],
            "x-lastdb-owner-openapi-sha256": source_doc["snapshots"][
                "contracts/snapshots/lastdb-owner-api.openapi.json"
            ],
        },
        "paths": {},
        "components": {"schemas": schemas},
    }
    SUBSET.write_text(json.dumps(subset, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return subset


def load_subset() -> dict:
    try:
        return json.loads(SUBSET.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read {SUBSET.name}: {exc}")


def render(schemas: dict) -> str:
    runtime = RUNTIME.read_text(encoding="utf-8")
    marker = "# --- generated data ---\n"
    if runtime.count(marker) != 1:
        fail(f"{RUNTIME.name} must hold one generated data marker")
    head, tail = runtime.split(marker)
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    lines = [
        "# GENERATED by lastdb_contract/generate.py from openapi.subset.json. Do not edit.\n",
        f"# lastdb commit {source.get('lastdb_commit', 'unknown')}\n",
        head,
        f"SCHEMAS = {pprint.pformat(schemas, width=110, sort_dicts=True)}\n",
        f"SOURCE = {pprint.pformat(source, width=110, sort_dicts=True)}\n",
        tail,
    ]
    return "".join(lines)


def write_generated(text: str) -> None:
    handle, temporary = tempfile.mkstemp(prefix=".contract.", suffix=".tmp", dir=ROOT)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, GENERATED)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def build_schemas(document: dict) -> dict:
    raw = ((document.get("components") or {}).get("schemas") or {})
    if not isinstance(raw, dict) or not raw:
        fail("openapi.subset.json has no components.schemas")
    schemas = {name: strip(schema, name) for name, schema in raw.items()}
    for _src, name in ROOTS:
        if name not in schemas:
            fail(f"subset missing required root schema {name}")
    return schemas


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--from-lastdb",
        metavar="DIR",
        help="rebuild openapi.subset.json and SOURCE.json from a lastdb checkout",
    )
    parser.add_argument("--write", action="store_true", help="write generated.py")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when generated.py does not match the current subset",
    )
    args = parser.parse_args()
    if args.from_lastdb:
        document = rebuild_subset(Path(args.from_lastdb).resolve())
    else:
        document = load_subset()
    schemas = build_schemas(document)
    text = render(schemas)
    if args.check:
        current = GENERATED.read_text(encoding="utf-8") if GENERATED.is_file() else ""
        if current != text:
            fail(f"{GENERATED.name} is stale; run: python3 lastdb_contract/generate.py --write")
        print(f"{GENERATED.name} matches openapi.subset.json")
        return 0
    if not args.write and not args.from_lastdb:
        parser.error("pass --write, --check, and/or --from-lastdb")
    if args.write or args.from_lastdb:
        write_generated(text)
        print(f"wrote {GENERATED.relative_to(ROOT.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
