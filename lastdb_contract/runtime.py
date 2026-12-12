"""Strict decoder runtime for the generated LastDB OpenAPI subset.

OpenAPI 3 leaves additionalProperties unspecified as allowed. Schemas that set
`additionalProperties: false` (LastDB closed objects) still refuse unknown
fields. Catalogue entries (`VersionedInterfaceListEntry`) stay open in the
snapshot, matching the Rust type that does not deny unknown fields.
"""

from __future__ import annotations

import json
import re

# --- generated data ---


class ContractError(ValueError):
    """A value that does not match a LastDB contract schema."""


def validate(schema, value, path="$"):
    """Return value when it matches schema (a component name or a schema object)."""
    problem = mismatch(SCHEMAS[schema] if isinstance(schema, str) else schema, value, path)
    if problem:
        raise ContractError(problem)
    return value


def mismatch(schema, value, path="$"):
    if schema is True:
        return None
    if schema is False:
        return f"{path}: no value is allowed here"
    if "$ref" in schema:
        return mismatch(SCHEMAS[schema["$ref"].rsplit("/", 1)[1]], value, path)
    if value is None and schema.get("nullable"):
        return None
    if "oneOf" in schema or "anyOf" in schema:
        found = _union(schema, value, path)
        if found:
            return found
    if "const" in schema and not _same(value, schema["const"]):
        return f"{path}: {value!r} is not {schema['const']!r}"
    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        return f"{path}: {value!r} is not one of {schema['enum']}"
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(name, value) for name in names):
            return f"{path}: expected {' or '.join(names)}, got {_kind(value)}"
    if isinstance(value, str):
        return _string(schema, value, path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: {value} is below {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: {value} is above {schema['maximum']}"
    if isinstance(value, list):
        return _array(schema, value, path)
    if isinstance(value, dict):
        return _object(schema, value, path)
    return None


def _union(schema, value, path):
    branches = schema.get("oneOf") or schema.get("anyOf")
    problems = [mismatch(branch, value, path) for branch in branches]
    matched = problems.count(None)
    if matched == 0:
        return f"{path}: matches no alternative ({'; '.join(problems)})"
    if matched > 1 and "oneOf" in schema:
        return f"{path}: matches {matched} alternatives, oneOf needs exactly one"
    return None


def _string(schema, value, path):
    if len(value) < schema.get("minLength", 0):
        return f"{path}: shorter than {schema['minLength']}"
    if "maxLength" in schema and len(value) > schema["maxLength"]:
        return f"{path}: longer than {schema['maxLength']}"
    if "pattern" in schema and not re.search(schema["pattern"], value):
        return f"{path}: does not match {schema['pattern']}"
    return None


def _array(schema, value, path):
    if len(value) < schema.get("minItems", 0):
        return f"{path}: has {len(value)} items, minimum is {schema['minItems']}"
    if "maxItems" in schema and len(value) > schema["maxItems"]:
        return f"{path}: has {len(value)} items, maximum is {schema['maxItems']}"
    if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
        return f"{path}: items are not unique"
    for index, item in enumerate(value):
        found = mismatch(schema.get("items", True), item, f"{path}[{index}]")
        if found:
            return found
    return None


def _object(schema, value, path):
    props = schema.get("properties", {})
    # OpenAPI 3: additionalProperties defaults to true when the keyword is absent.
    extra = schema.get("additionalProperties", True)
    for name in schema.get("required", []):
        if name not in value:
            return f"{path}: missing required field {name}"
    if len(value) < schema.get("minProperties", 0):
        return f"{path}: has fewer than {schema['minProperties']} fields"
    if "maxProperties" in schema and len(value) > schema["maxProperties"]:
        return f"{path}: has more than {schema['maxProperties']} fields"
    for name, item in value.items():
        sub = props.get(name, extra)
        if sub is False:
            return f"{path}: unknown field {name}"
        found = mismatch(sub, item, f"{path}.{name}")
        if found:
            return found
    return None


def _is(name, value):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return _kind(value) == name


def _kind(value):
    for kind, types in (
        ("null", type(None)),
        ("boolean", bool),
        ("integer", int),
        ("number", float),
        ("string", str),
        ("array", list),
        ("object", dict),
    ):
        if isinstance(value, types):
            return kind
    return type(value).__name__


def _same(value, expected):
    return value == expected and _kind(value) == _kind(expected)
