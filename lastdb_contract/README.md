# lastdb_contract

`openapi.subset.json` is the LastDB OpenAPI `$ref` closure decoded with pinned `jsonschema`.
`install.sh` puts a throwaway venv on `PATH` (PEP 668-safe on Homebrew macOS).
Rebuild: `python3 lastdb_contract/generate.py --from-lastdb /path/to/lastdb --check`.
