"""Decode LastDB registry and CLI JSON with generated OpenAPI contract types."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

_GENERATED_PATH = Path(__file__).resolve().parent / "generated.py"


def _load_generated() -> ModuleType:
    spec = importlib.util.spec_from_file_location("edgevector_lastdb_contract_generated", _GENERATED_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit("lastdb_contract: missing generated.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_generated = _load_generated()
ContractError = _generated.ContractError
SCHEMAS = _generated.SCHEMAS
SOURCE = _generated.SOURCE
validate = _generated.validate


def decode(name: str, value: object, caller: str):
    """Validate `value` as OpenAPI component `name` or exit with a clear contract error."""
    if name not in SCHEMAS:
        raise SystemExit(f"{caller}: unknown contract type {name!r}")
    try:
        return validate(name, value, path=name)
    except ContractError as exc:
        raise SystemExit(f"{caller}: {name} contract decode failed: {exc}") from None


def decode_json(name: str, raw: str | bytes, caller: str):
    """Parse JSON text then decode it as contract type `name`."""
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise SystemExit(f"{caller}: {name} reply is not valid JSON: {exc}") from None
    return decode(name, value, caller)


__all__ = [
    "ContractError",
    "SCHEMAS",
    "SOURCE",
    "decode",
    "decode_json",
    "validate",
]
