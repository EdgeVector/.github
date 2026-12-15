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

fail() {
  echo "lastdb-cloud proof: $*" >&2
  tail -n 80 "$home.log" 2>/dev/null >&2 || true
  exit 1
}

# The publisher's node enrolls for the local relay (LASTDB_DEV_LOCAL_RELAY), as `lastdb dev up` does
# for its owner node. LASTDB_ISOLATED_COPY lets this generated home declare its own schema.
LASTDB_HOME="$home" LASTDB_RELAY_URL="$LASTDB_RELAY_URL" LASTDB_DEV_LOCAL_RELAY=1 \
  LASTDB_ISOLATED_COPY=1 LASTDB_SUPPRESS_RECOVERY_PHRASE=1 \
  nohup "$daemon" --data-dir "$home" --socket-path "$socket" > "$home.log" 2>&1 < /dev/null &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for _ in $(seq 1 120); do
  "$cli" --data-dir "$home" status --json > /dev/null 2>&1 && break
  kill -0 "$pid" 2>/dev/null || fail "daemon exited before status was ready"
  sleep 0.5
done
"$cli" --data-dir "$home" status --json > /dev/null 2>&1 || fail "daemon never became ready"

create_json="$("$cli" --data-dir "$home" db create harness-proof --json)" || fail "db create failed"
db="$(printf '%s\n' "$create_json" | jq -er '.id')" || fail "db create JSON missing .id: $create_json"

# App API 5: SchemaRecordKeys is primary only (no alternates). No `source` on the body
# (unknown_fields on nightly-20261215-a31034580). Match people share_node seed shape.
jq -n '{isolated_copy: true, schema: {
  name: "HarnessNote",
  descriptive_name: "HarnessNote",
  purpose_statement: "Harness proof note.",
  schema_type: "Hash",
  record_keys: {primary: {kind: "hash"}},
  fields: ["id", "value"],
  field_types: {id: "String", value: "String"},
  field_descriptions: {id: "Harness proof note id.", value: "Harness proof note value."},
  field_versions: {id: 1, value: 1}
}}' > "$home.schema.json"
seed_json="$(curl -sS --unix-socket "$socket" -H 'X-LastDB-Client: lastdb-cloud-proof' \
  -H 'Content-Type: application/json' -X POST --data @"$home.schema.json" \
  "http://localhost/api/databases/$db/schemas/seed-system")" || fail "seed-system curl failed"
printf '%s\n' "$seed_json" | jq -e '.ok == true' > /dev/null \
  || fail "seed-system refused: $seed_json"

# Nightly speaks `lastdb write` (WriteRequest). Homebrew stable 0.23 still speaks `mutate`.
help="$("$cli" --help 2>&1 || true)"
if grep -qE '(^| )write(,| |$)' <<<"$help"; then
  jq -n --arg db "$db" '{mutations: [{
    schema: "HarnessNote",
    op: "create",
    database: $db,
    key: {hash: "n1"},
    record: {id: "n1", value: "written through the harness relay"}
  }]}' > "$home.write.json"
  write_json="$("$cli" --data-dir "$home" write "$home.write.json")" \
    || fail "write failed"
  printf '%s\n' "$write_json" | jq -e '.status == "applied" and .written == 1' > /dev/null \
    || fail "write JSON unexpected: $write_json"
elif grep -qE '(^| )mutate(,| |$)' <<<"$help"; then
  jq -n '{type: "mutation", schema: "HarnessNote", key_value: {hash: "n1"},
    record: {id: "n1", value: "written through the harness relay"},
    mutation_type: "create", expected: {type: "absent"}}' > "$home.mutation.json"
  mutate_json="$("$cli" --data-dir "$home" --db harness-proof mutate --request-file "$home.mutation.json" --durable)" \
    || fail "mutate failed"
  printf '%s\n' "$mutate_json" | jq -e '.written == 1' > /dev/null \
    || fail "mutate JSON unexpected: $mutate_json"
else
  fail "lastdb has neither write nor mutate: $help"
fi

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
  fail "the node did not send its spool to the relay: ${line:-no status line}"
fi
entries="$(find "$LASTDB_RELAY_STORE/logs/$db" -type f -name '*.json' 2>/dev/null | wc -l | tr -d ' ')"
if [ "$entries" -lt 1 ]; then
  fail "the relay holds no log entry of database $db"
fi
printf 'Harness proof: one record written on LastDB `%s`; spool %s of %s sent; the relay holds %s log entries of the database.\n' \
  "$("$cli" --version)" "$sent" "$sent" "$entries" >> "$GITHUB_STEP_SUMMARY"
