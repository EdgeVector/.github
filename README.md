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

**Which LastDB an app gates on (Tom, 2026-12-07).** LastDB keeps the app contract and proves it on every build; an app proves itself on a released LastDB in its own repository. The required job of an app uses the default, `stable`. A second job runs the same commands with `channel: nightly` and `continue-on-error: true`: a nightly that breaks the app is a warning, and it does not block a merge of the app. An app does not build LastDB from source, and it needs no scheduled run for LastDB changes.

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
