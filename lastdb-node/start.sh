#!/usr/bin/env bash
# Start a released LastDB on a fresh empty home. CHANNEL picks the release:
#   nightly  the newest signed DEV nightly. Development gate: required for merges.
#   stable   Homebrew stable. Release gate: waits neutrally when the app's
#            app_api_version is ahead of what stable serves (Tom, 2026-12-15).
# Never a pinned release. When the app declares app_api_version in lastdb-app.json,
# this script compares it with the release's APP_API_VERSION from source. A stable
# mismatch prints "waiting for stable: needs X, stable has Y", sets compatible=false,
# and exits 0 without starting the node. A nightly mismatch fails the development gate.
# The node holds generated data only. It runs until the job ends; a caller that wants a
# clean stop sends SIGTERM to the pid output.
set -euo pipefail

# LastDB releases only the Apple silicon build since EdgeVector/lastdb #1985
# (Tom, 2026-11-29). Run the caller's job on an Apple silicon macOS runner.
asset=lastdb-aarch64-apple-darwin
if [ "$(uname -s)-$(uname -m)" != "Darwin-arm64" ]; then
  echo "lastdb-node: LastDB releases ship only $asset; run this job on runs-on: macos-15" >&2
  exit 1
fi
sha256() { shasum -a 256 "$@"; }
case "$START" in
  true | false) ;;
  *) echo "lastdb-node: start must be true or false" >&2; exit 1 ;;
esac
case "${CHANNEL:=}" in
  stable | nightly) ;;
  *) echo "lastdb-node: channel must be stable or nightly" >&2; exit 1 ;;
esac
case "$START_SECONDS" in
  '' | *[!0-9]*) echo "lastdb-node: start-seconds must be a whole number" >&2; exit 1 ;;
esac

root="$RUNNER_TEMP/lastdb-node"
mkdir "$root" "$root/bin"

case "$CHANNEL" in
  stable)
    # The tap's latest release is the promoted one: not a draft and not a prerelease.
    repo=EdgeVector/homebrew-lastdb
    tag="$(gh release view -R "$repo" --json tagName,isDraft,isPrerelease \
      --jq 'select(.isDraft == false and .isPrerelease == false) | .tagName')"
    ;;
  nightly)
    repo=EdgeVector/lastdb
    tag="$(gh release list -R "$repo" --exclude-drafts --limit 30 \
      --json tagName,publishedAt \
      --jq '[.[] | select(.tagName | startswith("nightly-"))] | sort_by(.publishedAt) | last | .tagName')"
    ;;
  *)
    echo "lastdb-node: channel must be stable or nightly" >&2
    exit 1
    ;;
esac
if [ -z "$tag" ] || [ "$tag" = null ]; then
  echo "lastdb-node: no $CHANNEL release of $repo was found" >&2
  exit 1
fi
gh release download "$tag" -R "$repo" -D "$root/bin" \
  -p "$asset.tar.gz" -p "$asset.manifest.json" -p SHA256SUMS.txt
(cd "$root/bin" && grep " $asset.tar.gz\$" SHA256SUMS.txt | shasum -a 256 --check --status)
tar -xzf "$root/bin/$asset.tar.gz" -C "$root/bin"
manifest="$root/bin/$asset.manifest.json"
for name in lastdb lastdbd; do
  want="$(jq -er --arg name "$name" '.binaries[] | select(.name == $name) | .sha256' "$manifest")"
  have="$(sha256 "$root/bin/$name" | cut -d' ' -f1)"
  if [ "$want" != "$have" ]; then
    echo "lastdb-node: $name does not match the release manifest" >&2
    exit 1
  fi
done
revision="$(jq -er .source_git_oid "$manifest")"
version="$(jq -er .version "$manifest")"
archive_sum="$(sha256 "$root/bin/$asset.tar.gz" | cut -d' ' -f1)"
# A nightly tag ends in the first nine characters of its source commit. A stable tag is its version.
if [ "$CHANNEL" = nightly ] && [ "${tag##*-}" != "${revision:0:9}" ]; then
  echo "lastdb-node: the manifest names another source commit than the tag" >&2
  exit 1
fi
if [ "$CHANNEL" = stable ] && [ "$tag" != "v$version" ]; then
  echo "lastdb-node: the manifest names another version than the tag" >&2
  exit 1
fi
{
  printf 'channel=%s\n' "$CHANNEL"
  printf 'bin=%s\nlastdbd=%s\nlastdb=%s\n' "$root/bin" "$root/bin/lastdbd" "$root/bin/lastdb"
  printf 'tag=%s\nrevision=%s\nversion=%s\nsha256=%s\nlastdbd-sha256=%s\n' \
    "$tag" "$revision" "$version" "$archive_sum" "$have"
} >> "$GITHUB_OUTPUT"

# Compare the release's APP_API_VERSION with the app's declared app_api_version.
compat_args=(
  --channel "$CHANNEL"
  --revision "$revision"
  --version "$version"
  --tag "$tag"
)
case "${REQUIRED_APP_API_VERSION:-}" in
  skip-check | skip)
    compat_args+=(--manifest "")
    ;;
  '')
    compat_args+=(--manifest "${MANIFEST:-lastdb-app.json}")
    ;;
  *)
    compat_args+=(--manifest "" --required-app-api "$REQUIRED_APP_API_VERSION")
    ;;
esac
python3 "$GITHUB_ACTION_PATH/../app-api-compat/compat.py" "${compat_args[@]}"
# Re-read compatible from GITHUB_OUTPUT (compat.py appended it).
compatible="$(grep -E '^compatible=' "$GITHUB_OUTPUT" | tail -n1 | cut -d= -f2-)"
if [ "$compatible" != true ]; then
  # Release gate wait: programs are on disk for inspection, but do not start a node
  # and do not put them on PATH so later ungated steps cannot bind an old API by accident.
  printf 'LastDB %s waiting: %s at %s (app API behind the app declaration)\n' \
    "$CHANNEL" "$tag" "$revision" | tee -a "$GITHUB_STEP_SUMMARY"
  exit 0
fi

# The verified programs go on PATH for the later steps of the job, so `lastdb dev up` finds
# `lastdb` and the `lastdbd` next to it. Callers that start their own node use `start: "false"`.
echo "$root/bin" >> "$GITHUB_PATH"
if [ "$START" = false ]; then
  printf 'LastDB %s: %s at %s, tarball SHA-256 %s, lastdbd SHA-256 %s\n' \
    "$CHANNEL" "$tag" "$revision" "$archive_sum" "$have" | tee -a "$GITHUB_STEP_SUMMARY"
  exit 0
fi
mkdir -m 700 "$root/home"

socket="$root/q.sock"
log="$root/node.log"
# LASTDB_ISOLATED_COPY lets a job declare its own schemas on this generated home.
LASTDB_ISOLATED_COPY=1 LASTDB_SUPPRESS_RECOVERY_PHRASE=1 LASTDB_HOME="$root/home" \
  ENVIRONMENT=dev RUST_MIN_STACK=16777216 \
  nohup "$root/bin/lastdbd" --data-dir "$root/home" --socket-path "$socket" \
  > "$log" 2>&1 < /dev/null &
pid=$!
disown "$pid"

deadline=$((SECONDS + START_SECONDS))
healthy=0
while [ "$SECONDS" -lt "$deadline" ]; do
  if ! kill -0 "$pid" 2> /dev/null; then
    echo "lastdb-node: the node exited before it reported health" >&2
    tail -n 40 "$log" >&2
    exit 1
  fi
  if [ -S "$socket" ] && curl --silent --fail --max-time 5 --unix-socket "$socket" \
    http://localhost/health 2> /dev/null | jq -e '.status == "ok"' > /dev/null; then
    healthy=1
    break
  fi
  sleep 0.2
done
if [ "$healthy" != 1 ]; then
  echo "lastdb-node: the node did not report health in $START_SECONDS seconds" >&2
  tail -n 40 "$log" >&2
  exit 1
fi

version="$(curl --silent --fail --max-time 5 --unix-socket "$socket" http://localhost/api/version)"
api="$(jq -r .api_version <<< "$version")"
build="$(jq -r .build <<< "$version")"
format="unreported"
if [ -f "$root/home/data/laststore-pack-node-v1" ]; then
  format="$(tr -d '\n' < "$root/home/data/laststore-pack-node-v1" | cut -c1-80)"
fi

printf 'socket=%s\nhome=%s\nlog=%s\npid=%s\napi-version=%s\n' \
  "$socket" "$root/home" "$log" "$pid" "$api" >> "$GITHUB_OUTPUT"
printf 'LASTDB_SOCKET_PATH=%s\n' "$socket" >> "$GITHUB_ENV"
printf 'LastDB node (%s): %s at %s, tarball SHA-256 %s, lastdbd SHA-256 %s, build %s, API %s, home marker %s\n' \
  "$CHANNEL" "$tag" "$revision" "$archive_sum" "$have" "$build" "$api" "$format" | tee -a "$GITHUB_STEP_SUMMARY"
