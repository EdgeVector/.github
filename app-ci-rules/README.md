# app-ci-rules

Reports, as warnings, where an app repository does not follow the app CI rules. It never fails a
job unless `fail-on-findings: "true"` is set (a later change per repo).

| Rule | Finding |
|---|---|
| R1-path | a hand-built node path: `folddb.sock`, `apps.sock`, `/.lastdb/data`, `data/app-grants.json` |
| R1-route | a raw node route (`/api/...`, `/v1/...`) in a CI script (`.github/`, `scripts/`, `ci/`) |
| R1-error | matching on node error text (`alternate key filling`) |
| R2-start | a workflow or CI script that starts `lastdbd` or downloads the nightly, in a file with no `lastdb dev` |
| R3-vendor | a vendored SDK folder (`vendor/lastdb-app-sdk`). A copied Rust client is added when the crate exists |
| R4-trigger | a workflow with no `pull_request`, `workflow_dispatch` or `workflow_call` trigger |
| R4-main | an `if:` that limits a job to `main` |

Each finding is an annotation with the file and line, and a table in the job summary.

## Use

Call it from the repo's `ci-required` job, after checkout, pinned to a commit of this repo:

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
- uses: EdgeVector/.github/app-ci-rules@<sha of EdgeVector/.github main>
```

Skipped: Markdown, lock files, binaries, files over 1 MB, and `vendor/`, `node_modules/`, `dist/`, `target/`.
Comment-only lines are not scanned.

## Exceptions

Write `app-ci-rules-ok: <reason>` in a comment on the matched line or the line above. A reason is required.
A finding about a whole file (R4-trigger) takes the line anywhere in that file.
The vendored folder (R3-vendor) takes the line in a root file `.app-ci-rules`.
