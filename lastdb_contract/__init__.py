"""Decode LastDB registry/CLI JSON with openapi.subset.json via pinned jsonschema."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

_ID = "lastdb-contract://openapi.subset.json"
_DOC = {**json.loads(Path(__file__).with_name("openapi.subset.json").read_text()), "$id": _ID}
_REG = Registry().with_resource(_ID, Resource.from_contents(_DOC, default_specification=DRAFT202012))
SCHEMAS = _DOC.get("components", {}).get("schemas") or {}
_TREE_ID = "lastdb-contract://openapi.trees.json"
_TREE = {**json.loads(Path(__file__).with_name("openapi.trees.json").read_text()), "$id": _TREE_ID}
_REG = _REG.with_resource(_TREE_ID, Resource.from_contents(_TREE, default_specification=DRAFT202012))


def decode(name: str, value: object, caller: str, *, tree: bool = False):
    source = _TREE_ID if tree else _ID
    if name not in (_TREE["components"]["schemas"] if tree else SCHEMAS):
        raise SystemExit(f"{caller}: unknown contract type {name!r}")
    try:
        Draft202012Validator({"$ref": f"{source}#/components/schemas/{name}"}, registry=_REG).validate(value)
    except ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path)
        detail = f"{path}: {exc.message}" if path else exc.message
        raise SystemExit(f"{caller}: {name} contract decode failed: {detail}") from None
    return value


def decode_json(name: str, raw: str | bytes, caller: str):
    try:
        return decode(name, json.loads(raw), caller)
    except ValueError as exc:
        raise SystemExit(f"{caller}: {name} reply is not valid JSON: {exc}") from None
