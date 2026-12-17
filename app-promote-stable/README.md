# app-promote-stable

Qualifies a `next`-listed LastDB app release against the **released Homebrew `stable` LastDB** binary (`edgevector/lastdb/lastdb`) and automatically promotes that exact commit to the `stable` registry channel using a delegated `LASTDB_PUBLISH_KEY` secret.

This is the **release gate**. It does not block merges. The development gate is the
app's product CI against the newest signed DEV nightly (`lastdb-node` with
`channel: nightly`). When Homebrew stable's `APP_API_VERSION` is behind the
manifest's `app_api_version`, this action reports
`waiting for stable: needs X, stable has Y`, exits successfully without
promoting, and retries on the next main run once stable catches up.

## First stable release for a new app API

When the Homebrew gate needs an app before it can finish, the app owner can
dispatch promotion from the current, green main commit. Supply a numeric
`candidate-version`, the full `candidate-app-sha` from the signed production
`next` list and `require-check-name`. Use a hosted Apple silicon runner with
read access to actions, attestations, checks and contents. Ordinary runs
continue to select the latest finalized release.

The candidate path requires a pending Homebrew formula branch and matching
public prerelease. It checks the accepted source, native attestations, release
gates, exact formula, installed binaries, signatures, notarization and API.
It checks the app and its installed dependencies on those bytes before using
the existing delegated publisher to promote that exact public release.
Promote dependencies first. Confirm the active signed stable entry after
each publication. A failure after publishing requires a registry read before
any retry. This action cannot finalize the Homebrew release.

For API 6 and later, both released and candidate Homebrew qualifications verify
the full installed dependency set against the signed stable catalog. Each installed
dependency must match a stable version and source commit. Direct dependencies
must also satisfy their declared version ranges. The application being promoted
comes from its signed next release.

## What it does

1. **Fast pre-check (before installing Homebrew LastDB):**
   - Requires `lastdb-app.json` to declare a positive integer `app_api_version` (strict contracts; no old-format default). That field is the app's required app API plane; no separate minimum-version field is added.
   - Verifies `HEAD` is still the current tip of `main` (when `require-main-tip: "true"`).
   - Verifies an optional upstream check-run succeeded on `HEAD` (when `require-check-name` is set).
   - Queries `GET <registry_api>/v1/apps/<app_id>` with `LASTDB_PUBLISH_KEY`:
     - Skips cleanly when `lastdb-app.json`'s `version` is already listed on `stable` (when `skip-if-unchanged: "true"`).
     - Resolves the exact `next`-listed commit (`target_sha`) for `version` and verifies it is an ancestor of `HEAD` (`actions/checkout` must pass `fetch-depth: 0`).
   - For public apps, confirms that same `target_sha` is the signed `next/api/<app_api_version>` listing.
   - Checks the live `stable/api/<app_api_version>` signed catalogue to confirm every declared dependency range in `dependencies` is already satisfied on that app API plane.
   - Compares Homebrew stable's `APP_API_VERSION` (from the release's source) with the manifest. When stable is behind, writes the waiting notice and skips with success.
2. **Qualifies on released Homebrew `stable` LastDB (`macos-15`):**
   - Installs `edgevector/lastdb/lastdb` from Homebrew and verifies it is a non-nightly stable release.
   - **Public apps:** before installing, runs `lastdb app list <app> --channel next --json` with that Homebrew binary. A LastDB node reads only `<channel>/api/<APP_API_VERSION>/`. If Homebrew resolves a different next SHA than `target_sha` (or none), the action fails immediately and states that promotion cannot proceed until Homebrew stable LastDB serves the manifest's `app_api_version`. Otherwise it boots an isolated `lastdb dev up` session, installs the signed `next` listing (`lastdb app install <app> --channel next --accept-install`, approving only declared dependency plans), verifies `lastdb app status <app> --check --json` reports `state == "current"` and `installed_release == target_sha`, and deletes the session.
   - **Private apps:** runs `lastdb dev check --json` on a disposable copy of `target_sha` using Homebrew `stable` (verifying `prepare`, schemas, grants, and `probe`). Homebrew must still serve the manifest's `app_api_version` or bind fails with the node contract error.
3. **Promotes to `stable`:**
   - Publishes `target_sha` to `--channel stable` using the same Homebrew `stable` `lastdb` binary (daemon-free, empty temp `--data-dir`), so the signed `stable` listing records the exact Homebrew `stable` `lastdb_build` that qualified it.

## Usage

Pin by full 40-character commit SHA and run on Apple Silicon macOS (`runs-on: macos-15`) after `EdgeVector/.github/app-publish` has published `next`:

```yaml
jobs:
  promote-stable:
    needs: publish-next
    runs-on: macos-15
    timeout-minutes: 25
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: EdgeVector/.github/app-promote-stable@<40-char-sha>
        with:
          publish-key: ${{ secrets.LASTDB_PUBLISH_KEY }}
          source-app-id: ${{ secrets.EDGEVECTOR_APP_ID }}
          source-app-private-key: ${{ secrets.EDGEVECTOR_APP_PRIVATE_KEY }}
          source-token: ${{ secrets.APP_SOURCE_TOKEN || secrets.APP_SOURCE_READ_TOKEN || secrets.GH_PAT }}
```

Keep `github-token` at its default (`${{ github.token }}`) so `--mode check` and any `gh` subprocesses during qualification stay on the repo's own token pool (`1,000/hr` per repo) while private `EdgeVector/*` source clones use Git smart HTTP (`0` REST API cost) via `source-app-*` (`15,000/hr` org App pool) or `source-token`.

Publishing with a `prod` `LASTDB_PUBLISH_KEY` requires no extra endpoint configuration. When targeting `dev`, provide `LASTDB_DEV_ENVIRONMENTS_JSON` (in `env` or via the `dev-environments-json` input, matching `EdgeVector/lastdb#2269`) or explicit `LASTDB_REGISTRY_API_URL` / `LASTDB_REGISTRY_INDEX_URL` overrides.
