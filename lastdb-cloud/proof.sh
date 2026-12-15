#!/usr/bin/env bash
# The harness's own proof, run by .github/workflows/lastdb-cloud-proof.yml after the action
# set up a local relay. A released node writes one real record in a database of its own and
# syncs it to the relay: its spool must drain and the relay must hold that database's log.
# The node runs on a fresh generated home and holds generated data only.
set -euo pipefail

: "${LASTDB_RELAY_URL:?run the lastdb-cloud action first}"
: "${LASTDB_RELAY_STORE:?run the lastdb-cloud action first}"
cli="$(command -v lastdb)"
daemon="$(command -v lastdbd)"
home="$(mktemp -d "$RUNNER_TEMP/lastdb-cloud-proof.XXXXXXXX")"
chmod 700 "$home"
socket="$home/owner.sock"

# The publisher's node enrolls for the local relay (LASTDB_DEV_LOCAL_RELAY), as `lastdb dev up` does
# for its owner node. LASTDB_ISOLATED_COPY lets this generated home declare its own schema.
LASTDB_HOME="$home" LASTDB_RELAY_URL="$LASTDB_RELAY_URL" LASTDB_DEV_LOCAL_RELAY=1 \
  LASTDB_ISOLATED_COPY=1 LASTDB_SUPPRESS_RECOVERY_PHRASE=1 \
  nohup "$daemon" --data-dir "$home" --socket-path "$socket" > "$home.log" 2>&1 < /dev/null &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for _ in $(seq 1 120); do
  "$cli" --data-dir "$home" status --json > /dev/null 2>&1 && break
  kill -0 "$pid" 2>/dev/null || { tail -n 50 "$home.log" >&2; exit 1; }
  sleep 0.5
done

db="$("$cli" --data-dir "$home" db create harness-proof --json | jq -er .id)"
# App API 5 SchemaRecordKeys is primary only; an alternates member is refused
# (jq -e exit 4 on seed-system). Stable may still accept {}. Never send it.
jq -n '{isolated_copy: true, schema: {source: "system_seed", name: "HarnessNote",
  descriptive_name: "HarnessNote", schema_type: "Hash",
  record_keys: {primary: {kind: "hash"}},
  fields: ["id", "value"], field_types: {id: "String", value: "String"},
  field_descriptions: {id: "Harness proof note id", value: "Harness proof note value"},
  field_versions: {id: 1, value: 1}}}' > "$home.schema.json"
curl -sf --unix-socket "$socket" -H 'X-LastDB-Client: lastdb-cloud-proof' \
  -H 'Content-Type: application/json' -X POST --data @"$home.schema.json" \
  "http://localhost/api/databases/$db/schemas/seed-system" | jq -e '.ok == true' > /dev/null
jq -n '{type: "mutation", schema: "HarnessNote", key_value: {hash: "n1"},
  record: {id: "n1", value: "written through the harness relay"},
  mutation_type: "create", expected: {type: "absent"}}' > "$home.mutation.json"
"$cli" --data-dir "$home" --db harness-proof mutate --request-file "$home.mutation.json" --durable |
  jq -e '.written == 1' > /dev/null

# The node sends its spool to the relay on its own. Wait for it to drain.
sent=""
for _ in $(seq 1 120); do
  line="$("$cli" --data-dir "$home" status | grep "^Database $db" || true)"
  if [[ "$line" =~ spool\ ([0-9]+)\ of\ ([0-9]+)\ sent ]] && [ "${BASH_REMATCH[2]}" -gt 0 ] &&
     [ "${BASH_REMATCH[1]}" = "${BASH_REMATCH[2]}" ]; then
    sent="${BASH_REMATCH[1]}"
    break
  fi
  sleep 0.5
done
if [ -z "$sent" ]; then
  echo "lastdb-cloud proof: the node did not send its spool to the relay: ${line:-no status line}" >&2
  tail -n 50 "$home.log" >&2
  exit 1
fi
entries="$(find "$LASTDB_RELAY_STORE/logs/$db" -type f -name '*.json' 2>/dev/null | wc -l | tr -d ' ')"
if [ "$entries" -lt 1 ]; then
  echo "lastdb-cloud proof: the relay holds no log entry of database $db" >&2
  exit 1
fi
printf 'Harness proof: one record written on LastDB `%s`; spool %s of %s sent; the relay holds %s log entries of the database.\n' \
  "$("$cli" --version)" "$sent" "$sent" "$entries" >> "$GITHUB_STEP_SUMMARY"
