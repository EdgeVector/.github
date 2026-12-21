#!/usr/bin/env bash
# Use only a fresh, disposable GitHub-hosted Mac. No publisher credentials.
# The macOS runner's bash is 3.2. A failing `[[ ]]` does not stop that shell
# under `set -e`, so each assertion exits itself.
set -euo pipefail
exec </dev/null
[[ "$RUNNER_ENVIRONMENT" == github-hosted && ! -e "$HOME/.lastdb" ]] || exit 1
for label in com.edgevector.lastdbd com.edgevector.lastdb-app-registry; do
    [[ ! -e "$HOME/Library/LaunchAgents/$label.plist" ]] || exit 1
    if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then exit 1; fi
done

app="$(jq -er '.app_id | select(test("^[a-z][a-z0-9-]*$"))' lastdb-app.json)"
api="$(jq -er .app_api_version lastdb-app.json)"
version="$(jq -er .version "$PLAN/release.json")"
brew install edgevector/lastdb/lastdb
pair="$(brew --prefix lastdb)/bin"
for bin in lastdb lastdbd; do
    expected="$(jq -er --arg bin "$bin" '.binaries[] | select(.name == $bin) | .sha256' "$PLAN/release.json")"
    have="$(shasum -a 256 "$pair/$bin" | cut -d' ' -f1)"
    if [[ "$have" != "$expected" ]]; then
        echo "Homebrew $bin does not match promoted LastDB $version ($("$pair/$bin" --version))" >&2
        exit 1
    fi
done

wait_for_release() {
    local _
    for _ in {1..60}; do
        if lastdb status --json 2>/dev/null |
            jq -e --arg version "$1" '.running and .daemon_build == $version' >/dev/null; then
            return 0
        fi
        sleep 1
    done
    echo "LastDB $1 did not become ready" >&2
    return 1
}

installed_revision() {
    lastdb app status "$app" --check --json |
        jq -er --arg app "$app" --argjson api "$api" '
            .items | select(type == "array" and length == 1) | .[0]
            | select(.app == $app and .state == "current" and .probe == null)
            | select(.receipt.app_id == $app and .receipt.channel == "stable")
            | select(.receipt.trust == "pinned" and (.receipt.trust_key | length > 0))
            | select(.receipt.app_api_version == $api and .receipt.sha == .installed_release)
            | .installed_release | select(test("^[0-9a-f]{40}$"))'
}

case "$OPERATION" in
    install)
        lastdb setup --app "$app" --non-interactive --json > "$PLAN/setup.json"
        wait_for_release "$version"
        revision="$(jq -er --arg app "$app" '
            select(.ready and .app.id == $app and .app.state == "ready" and .app.channel == "stable")
            | .app.revision' "$PLAN/setup.json")"
        [[ "$(installed_revision)" == "$revision" ]] || exit 1
        echo "Signed stable $app at $revision passed the installed probe on $version." >> "$GITHUB_STEP_SUMMARY"
        ;;
    upgrade)
        previous="$(jq -er .version "$PLAN/prior.json")"
        old="$(jq -er .pair "$PLAN/prior.json")"
        format="$(jq -er .format "$PLAN/prior.json")"
        for dir in "$old" "$pair"; do
            accepted="$("$dir/lastdbd" --accepted-home-format)"
            [[ "${accepted%%$'\n'*}" == "format=$format" ]] || exit 1
        done
        "$old/lastdb" service install --json >/dev/null
        export PATH="$HOME/.local/bin:$PATH"
        wait_for_release "$previous"
        "$old/lastdb" app install "$app" --accept-install --json >/dev/null
        revision="$(installed_revision)"
        lastdb upgrade --pair "$pair" --json >/dev/null
        wait_for_release "$version"
        [[ "$(installed_revision)" == "$revision" ]] || exit 1
        lastdb upgrade --rollback --json >/dev/null
        wait_for_release "$previous"
        [[ "$(installed_revision)" == "$revision" ]] || exit 1
        echo "Signed stable $app retained $revision through $previous → $version → $previous." >> "$GITHUB_STEP_SUMMARY"
        ;;
    *) exit 1 ;;
esac
echo 'ready=true' >> "$GITHUB_OUTPUT"
