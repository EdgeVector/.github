# lastdb_contract

Generated OpenAPI subset used by the shared app CI actions to decode:

- registry HTTP replies (`OwnerAppResponse`, `PublishAppResponse`)
- signed catalogues (`SignedInterfaceListEnvelope`, `VersionedInterfaceListDoc`)
- `lastdb app publish --json` (`AppPublishJson`)

`openapi.subset.json` is the `$ref` closure of those component schemas from LastDB's
committed OpenAPI snapshots. `generated.py` is produced from that subset. Neither file is a
hand-written type mirror.

```bash
# Rebuild subset + generated module from a lastdb checkout:
python3 lastdb_contract/generate.py --from-lastdb /path/to/lastdb --write

# After editing openapi.subset.json, regenerate only generated.py:
python3 lastdb_contract/generate.py --write

# CI freshness check:
python3 lastdb_contract/generate.py --check
```

Pin recorded in `SOURCE.json`.
