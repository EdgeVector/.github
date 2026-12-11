#!/usr/bin/env bash
# Give an app's CI job a relay to share through. The job's own nodes and recipes do the rest.
#
#   local  `lastdb dev-relay`, the relay of the released CLI (the one `lastdb dev up` runs),
#          on 127.0.0.1 with a fresh store under RUNNER_TEMP. No account, no secret, nothing
#          is built from source. The relay runs until the job ends.
#   dev    LastDB Cloud DEV. No relay address: each node enrolls its own fresh DEV account
#          with `lastdb --data-dir <home> cloud connect --dev --json`, and its saved
#          credentials name the relay. An app cannot delete a DEV account: LastDB Cloud's DEV
#          sweep removes a relay database after 14 idle days; the account rows stay. The DEV relay is shared, so a
#          caller serializes its live runs (a concurrency group).
#
# Rule (since 2026-12-11): the
# layer below ships the harness for the layer above. An app proves its sharing here, in its
# own repository; LastDB Cloud does not run app code.
set -euo pipefail

say() { printf '%s\n' "$*" >> "$GITHUB_STEP_SUMMARY"; }
out() { printf '%s=%s\n' "$1" "$2" >> "$GITHUB_OUTPUT"; }

case "$TARGET" in
  local)
    store="$(mktemp -d "$RUNNER_TEMP/lastdb-relay.XXXXXXXX")"
    chmod 700 "$store"
    nohup "$LASTDB_BIN/lastdb" dev-relay --store "$store" --port 0 \
      > "$store.stdout" 2> "$store.log" < /dev/null &
    pid=$!
    port=""
    for _ in $(seq 1 200); do
      if ! kill -0 "$pid" 2>/dev/null; then
        echo "lastdb-cloud: the relay exited before it announced its port" >&2
        tail -n 50 "$store.log" >&2 || true
        exit 1
      fi
      if [ -s "$store/address" ]; then
        port="$(tr -d '[:space:]' < "$store/address")"
        break
      fi
      sleep 0.1
    done
    case "$port" in
      '' | *[!0-9]*) echo "lastdb-cloud: the relay announced no port" >&2; exit 1 ;;
    esac
    # The relay announces only after it binds. Connect once to be sure it accepts.
    if ! (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      echo "lastdb-cloud: the relay on 127.0.0.1:$port does not accept connections" >&2
      exit 1
    fi
    url="http://127.0.0.1:$port"
    {
      printf 'LASTDB_CLOUD_TARGET=local\n'
      printf 'LASTDB_RELAY_URL=%s\n' "$url"
      printf 'LASTDB_RELAY_PID=%s\n' "$pid"
      printf 'LASTDB_RELAY_STORE=%s\n' "$store"
    } >> "$GITHUB_ENV"
    out target local; out relay-url "$url"; out relay-pid "$pid"; out relay-store "$store"
    say "LastDB Cloud for app CI: local relay \`$url\` (\`lastdb dev-relay\` of LastDB $LASTDB_CHANNEL \`$LASTDB_VERSION\`), no account, no secret."
    ;;
  dev)
    case "$EVENT_NAME" in
      pull_request | pull_request_target)
        echo "lastdb-cloud: target dev is opt-in and never runs on $EVENT_NAME; use workflow_dispatch or schedule" >&2
        exit 1 ;;
    esac
    if [ -z "$(printf '%s' "$DEV_ENVIRONMENTS_JSON" | tr -d '[:space:]')" ]; then
      echo "lastdb-cloud: target dev needs dev-environments-json (secrets.LASTDB_DEV_ENVIRONMENTS_JSON)" >&2
      exit 1
    fi
    # Mask every string of the profile before anything can print it.
    jq -r '[.. | strings | select(length > 3)] | unique | .[]' <<< "$DEV_ENVIRONMENTS_JSON" |
      while IFS= read -r value; do printf '::add-mask::%s\n' "$value"; done
    if ! jq -e '(.environments.dev // .) | .cloud_api | strings | select(length > 0)' \
        <<< "$DEV_ENVIRONMENTS_JSON" > /dev/null; then
      echo "lastdb-cloud: dev-environments-json has no DEV cloud_api" >&2
      exit 1
    fi
    delimiter="LASTDB_DEV_$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
    {
      printf 'LASTDB_CLOUD_TARGET=dev\n'
      printf 'LASTDB_DEV_ENVIRONMENTS_JSON<<%s\n' "$delimiter"
      printf '%s\n' "$DEV_ENVIRONMENTS_JSON"
      printf '%s\n' "$delimiter"
    } >> "$GITHUB_ENV"
    out target dev; out relay-url ""; out relay-pid ""; out relay-store ""
    say "LastDB Cloud for app CI: LastDB Cloud DEV for LastDB $LASTDB_CHANNEL \`$LASTDB_VERSION\`. Each node enrolls a fresh DEV account with \`lastdb cloud connect --dev\`; LastDB Cloud's DEV sweep removes idle relay databases after 14 days; the account rows stay."
    ;;
  *)
    echo "lastdb-cloud: target must be local or dev" >&2
    exit 1 ;;
esac
