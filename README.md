# EdgeVector org defaults

Org-wide defaults and SHA-pinned GitHub Actions composite policy checks for `EdgeVector/*` repositories.

The public LastDB URL is https://lastdb.com.
First-run LastDB install instructions are at https://lastdb.com/llms.txt.

## Shared SHA-pinned CI policy actions

Callers pin these composite actions by full 40-character commit SHA so repository PRs cannot weaken policy gates inline:

- `EdgeVector/.github/generated-evidence@<sha>` — reject committed logs, raw dumps, and oversized generated evidence.
- `EdgeVector/.github/secret-scan@<sha>` — scan tracked text files for high-confidence secrets without printing values.
- `EdgeVector/.github/no-build-artifacts@<sha>` — block build/cache trees (`target/`, `node_modules/`, `__pycache__/`) and blobs over 2 MiB.
- `EdgeVector/.github/source-diff-policy@<sha>` — enforce changed source file-size caps, touched Rust function-size caps, and `clippy::too_many_arguments` ratchets on PR diffs.
- `EdgeVector/.github/layer-check@<sha>` — enforce intra-crate Rust module layer order declared in `<crate>/layers.toml`.
- `EdgeVector/.github/install-ripgrep@<sha>` — install SHA-256-verified `ripgrep` 14.1.0 onto `$GITHUB_PATH` when absent.

## CI points down the layers

**Rule (since 2026-12-11).** CI checks point down only. A repository's CI installs released versions of the repositories it builds on; it never checks out, clones, runs or names a repository above it. A lower layer protects the layers above it with its own contract and a sample consumer it writes itself (as LastDB's app contract does), never by running theirs. An app never checks out another app: it installs that app's App Registry release, as declared in `lastdb-app.json` `dependencies`.

Layers, bottom up: this library; the LastDB core; LastDB Cloud; the App Registry (the signed catalog of apps, publishing, dependency resolution and revocation, which every app install and upgrade goes through); distribution (packaging and the website); apps and developer tools. Repositories outside the product stack (host tooling, marketing sites) say so and are not scanned.

Each repository states its own place in `.ci-layer.toml` at its root. There is no central map, so a public repository never has to name a private one:

```toml
layer = "app"                                # library | core | cloud | registry | distribution | app | tool | outside
depends_on = ["lastdb"]                      # EdgeVector repositories below this one that CI may use
publishes_to = []                            # repositories this one's release writes its own build to (e.g. a Homebrew tap)
```

The shared action scans tracked workflows, scripts, Git submodules, build entry points, package manifests and lockfiles at every depth. It reads files without executing the scanned code. The default mode reports findings. Use the blocking setting in the required workflow after the repository passes.

```yaml
steps:
  - uses: actions/checkout@<sha>
    with:
      persist-credentials: false
  - uses: EdgeVector/.github/repo-layer-check@<sha>
    with:
      fail-on-findings: "true"
```

- Declare a pinned lower-level Git input in both `depends_on` and `source_inputs`. A Git source for an app dependency is rejected even if the repository is named in `depends_on`. Runtime peers come from the app manifest. Use `registry_apps` for signed CI-only app inputs.
- A destination in `publishes_to` permits references only in exact `publication_paths` for release writers and `release_paths` for consumers of this repository’s own historical binaries. Neither permits Git checkout or cross-repository workflow dispatch.
- The Registry check reports `L2-app` at the caller when it finds an undeclared app ID in `setup --app`, `app install`, `app upgrade` or a reusable workflow input. It follows simple assignments, aliases, loops, positional shell helpers and literal argument lists. It also inspects nested script directories. Below the app layer, an unresolved target is a finding. Document an owned dynamic starter on the exact command line or directly above it. An app can exercise itself and its declared dependencies. Only apps and tools can declare extra signed CI inputs in `registry_apps`.
- Keep the lower layer’s sample in its own checkout or signed local index. Run `app-stable-install` in the app repository. In distribution repositories, a standalone `workflow_dispatch` customer journey and scripts reachable only from that journey are outside the app-ID check. Adding an automated trigger or calling the script from an automated workflow brings it into scope. The other checks still apply.
- The action checks common Git and package URL forms, remote dispatches, hosted catalog commands in lower layers and Cloud CLI calls from core. Review runtime values, computed targets, custom clients, indirect script calls, release pins and credentials separately. Static analysis cannot establish a live dependency in every language.
- For an intentional reference in a script or workflow, place `# repo-layer-check-ok: <specific reason>` on the line or just above. Package sources cannot opt out this way. Treat unreadable tracked manifests as findings.

## Shared app CI on a real LastDB node

- `EdgeVector/.github/app-publish@<sha>` — publish a LastDB app from CI with a delegated `LASTDB_PUBLISH_KEY` secret (no running `lastdbd`, no root identity key). Checks `main`-tip currency, optional required check-run status, and target-channel version status before fetching the verified nightly CLI via `lastdb-node` (`start: "false"`). Apple silicon macOS runners only (`runs-on: macos-15`).
- `EdgeVector/.github/app-promote-stable@<sha>` — qualify a `next`-listed LastDB app release against the released Homebrew `stable` LastDB (`edgevector/lastdb/lastdb`) plus live `stable` dependency closure, then promote that exact commit to `stable` with `LASTDB_PUBLISH_KEY`. Uses `github-token` strictly for repo REST checks and `source-app-id`/`source-app-private-key` or `source-token` only for zero-REST Git smart HTTP clones of private `EdgeVector/*` dependencies. Apple silicon macOS runners only (`runs-on: macos-15`).
- `EdgeVector/.github/edgevector-source-auth@<sha>` — configure isolated `0600` `GIT_CONFIG_GLOBAL` + `GIT_CONFIG_NOSYSTEM=1` for zero-REST Git smart HTTP clones of private `EdgeVector/*` repositories using a GitHub App installation token (`app-id` + `app-private-key`, `15,000/hr` org pool) or fallback `source-token`, without overwriting `GH_TOKEN` in `GITHUB_ENV`.
- `EdgeVector/.github/lastdb-node@<sha>` — download a released LastDB, verify its checksums, and start it on a fresh empty home. `channel: stable` (the default) is the newest stable release, the one Homebrew installs; `channel: nightly` is the newest `EdgeVector/lastdb` nightly. An app's job then runs its real commands against the socket in `LASTDB_SOCKET_PATH` (also the `socket` output). The job summary records the channel, the release tag, source commit, checksum, API version and home marker. With `start: "false"` it only fetches and verifies the programs and puts their directory on `PATH`, so a later step runs `lastdb dev up` (the way an app job should start a node). Apple silicon macOS runners only (`runs-on: macos-15`): LastDB releases only the `aarch64-apple-darwin` build since EdgeVector/lastdb#1985.

```yaml
steps:
  - uses: actions/checkout@<sha>
  - uses: EdgeVector/.github/lastdb-node@<sha>
  - run: python3 scripts/ci-lastdb-node.py   # the app's own script
```

- `EdgeVector/.github/app-dependency@<sha>` — fetch an app that the caller declares in `lastdb-app.json` `dependencies` from the App Registry, the way an app CI job uses another app (never a checkout of the other app's repository). It reads the public PROD signed release list (`<index>/<channel>/api/<api_version>/releases.signed.json`), verifies its Ed25519 signature with the pinned registry list key, picks the newest `listed` release that satisfies the range, checks the tarball's size and SHA-256 against the signed list, and extracts it into `path`. Inputs: `app-id`, `path`, `version-range` (default: the range in the caller's manifest, `manifest: lastdb-app.json`), `channel` (`stable` by default, or `next`), `api-version` (`1`). Outputs: `version`, `sha` (the release's source commit), `sha256`, `range`, `path`, `source`; the job summary records them. Runs on any runner with `python3` and OpenSSL 3 (or Python `cryptography`).

```yaml
steps:
  - uses: actions/checkout@<sha>
  - id: people
    uses: EdgeVector/.github/app-dependency@<sha>
    with:
      app-id: people          # range from lastdb-app.json dependencies
      path: people-source
  - run: python3 ci/recipe.py --people people-source --people-sha "${{ steps.people.outputs.sha }}"
```

- `EdgeVector/.github/lastdb-cloud@<sha>` — the LastDB Cloud harness for an app's CI (2026-12-11: the layer below ships the harness for the layer above, so an app proves its sharing in its own repository and LastDB Cloud does not run app code). It fetches the released LastDB like `lastdb-node` (`start: "false"`, so use one or the other in a job) and gives the job a relay. `target: local` (the default) starts `lastdb dev-relay`, the relay of the released CLI that `lastdb dev up` runs, on `127.0.0.1` with a fresh store: no account, no secret, nothing built from source. It exports `LASTDB_RELAY_URL`, `LASTDB_RELAY_PID` and `LASTDB_RELAY_STORE`; the job starts its own nodes with that `LASTDB_RELAY_URL`, and the publisher's node also sets `LASTDB_DEV_LOCAL_RELAY=1`, as `lastdb dev up` does for its owner. `target: dev` is opt-in, refuses `pull_request` events and takes `dev-environments-json: ${{ secrets.LASTDB_DEV_ENVIRONMENTS_JSON }}`: it masks the profile and exports it, and each node enrolls a fresh LastDB Cloud DEV account with `lastdb --data-dir <home> cloud connect --dev --json`. An app cannot delete a DEV account: LastDB Cloud's DEV sweep removes a relay database after 14 days without an append, and the account rows stay. The DEV relay is shared, so put live runs in a concurrency group. An app's live DEV check warns and does not block publication. `lastdb-cloud-proof.yml` proves the action on every change: a released node writes a record and syncs it through the local relay, on stable (the gate) and the nightly (a warning).

```yaml
jobs:
  sharing:
    runs-on: macos-15
    steps:
      - uses: actions/checkout@<sha>
        with:
          persist-credentials: false
      - uses: EdgeVector/.github/lastdb-cloud@<sha>    # target: local
      - run: python3 ci/sharing.py --relay-url "$LASTDB_RELAY_URL"   # the app's own recipe
```

**Which LastDB an app gates on (since 2026-12-15).** LastDB keeps the app contract and proves it on every build; an app proves itself on a released LastDB in its own repository. Apps call the reusable workflow `app-lastdb-gates.yml`:

1. **Development (required for merges):** newest signed DEV nightly. A failure blocks `ci-required`. No `continue-on-error`.
2. **Release (neutral when waiting):** Homebrew stable. When the app’s `app_api_version` is ahead of stable’s `APP_API_VERSION`, CI prints `waiting for stable: needs X, stable has Y` and succeeds without running the product command. Compatible stable recipe failures do not block merges.

```yaml
jobs:
  lastdb-gates:
    uses: EdgeVector/.github/.github/workflows/app-lastdb-gates.yml@<sha>
    with:
      command: bash scripts/product-operations.sh
  ci-required:
    needs: [lastdb-gates]
    # ... require needs.lastdb-gates.result == success
```

### Refresh the stable operation

A product workflow can independently recheck its own default branch when
Homebrew promotes a compatible release. Add a staggered six-hour schedule
and a boolean manual input alongside the existing `workflow_call`. Keep each
gate's command, setup and required job name. For a file named
`product-gates.yml` the caller looks like this.

```yaml
on:
  workflow_call:
  schedule:
    - cron: '17 0,6,12,18 * * *'
  workflow_dispatch:
    inputs:
      stable_refresh:
        type: boolean
        default: false

permissions:
  contents: read

jobs:
  lastdb-gates:
    uses: EdgeVector/.github/.github/workflows/app-lastdb-gates.yml@<full-commit>
    with:
      stable-refresh: ${{ (github.event_name == 'schedule' && contains(github.workflow_ref, '/.github/workflows/product-gates.yml@')) || (github.event_name == 'workflow_dispatch' && inputs.stable_refresh == true) }}
      command: bash scripts/product-operations.sh
      required-job-name: product-gates-required
```

Match the file name to keep other scheduled callers on the usual dual gates.
Use distinct required job names for multiple operations. Direct refreshes
skip development and run the release command only if the declared API matches
the [attested release](stable-recheck/README.md). A refresh fails on a failed
or skipped compatible command or on a release change during the operation.
Only successful operations save a cache marker for the exact app revision,
operation, release tag, native source and archive digest. A scheduled cache
hit links to the earlier run. An incompatible API waits. Neither produces a
new product result. A cache miss retries the operation.

Run `gh workflow run product-gates.yml --ref main -f stable_refresh=true` in
the app repository to repeat the operation even on a cache hit. This path
never publishes an app. Existing development and release rules still apply
to normal calls and default manual runs.

A job that starts its own nodes passes `start: "false"`. The action then only downloads and verifies, and the job reads the `lastdbd`, `lastdb`, `tag`, `revision`, `version` and `sha256` outputs.

The node holds generated data only and ends with the job. The home allows `POST /api/schemas/seed-system` with `isolated_copy: true`, so a job can declare its own schemas.
