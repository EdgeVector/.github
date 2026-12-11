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

- `EdgeVector/.github/repo-layer-check@<sha>` — report, as warnings, every `EdgeVector/<repo>` that a CI file (`.github/`, `scripts/`, `ci/`, `.ci/`, `.gitmodules`) checks out (`L1-checkout`) or names (`L1-name`) when it is not this repository, this library, or listed in `depends_on` / `publishes_to`; and a missing or invalid `.ci-layer.toml` (`L0-config`). Exception: `repo-layer-check-ok: <reason>` in a comment on the line or the line above. `fail-on-findings: "true"` turns the warnings into a failure; that switch comes once the findings are moved.

```yaml
steps:
  - uses: actions/checkout@<sha>
    with:
      persist-credentials: false
  - uses: EdgeVector/.github/repo-layer-check@<sha>
```

The check reads names, so it cannot see a job that probes a live environment without naming a repository; live checks belong to the layer that deploys that environment.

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

**Which LastDB an app gates on (since 2026-12-07).** LastDB keeps the app contract and proves it on every build; an app proves itself on a released LastDB in its own repository. The required job of an app uses the default, `stable`. A second job runs the same commands with `channel: nightly` and `continue-on-error: true`: a nightly that breaks the app is a warning, and it does not block a merge of the app. An app does not build LastDB from source, and it needs no scheduled run for LastDB changes.

```yaml
jobs:
  product-operations:              # required: the gate
    runs-on: macos-15
    steps:
      - uses: actions/checkout@<sha>
      - uses: EdgeVector/.github/lastdb-node@<sha>
      - run: scripts/product-operations.sh
  product-operations-nightly:      # not required: a warning
    runs-on: macos-15
    continue-on-error: true
    steps:
      - uses: actions/checkout@<sha>
      - uses: EdgeVector/.github/lastdb-node@<sha>
        with:
          channel: nightly
      - run: scripts/product-operations.sh
```

A job that starts its own nodes passes `start: "false"`. The action then only downloads and verifies, and the job reads the `lastdbd`, `lastdb`, `tag`, `revision`, `version` and `sha256` outputs.

The node holds generated data only and ends with the job. The home allows `POST /api/schemas/seed-system` with `isolated_copy: true`, so a job can declare its own schemas.
