# app-ci-rules

Reports, as warnings, where an app repository does not follow the app CI rules. It never fails a
job unless `fail-on-findings: "true"` is set (a later change per repo).

| Rule | Finding |
|---|---|
| R1-path | a hand-built node path: `folddb.sock`, `apps.sock`, `/.lastdb/data`, `data/app-grants.json` |
| R1-route | a raw node route (`/api/...`, `/v1/...`) in a CI script (`.github/`, `scripts/`, `ci/`) |
| R1-error | matching on node error text (`alternate key filling`) |
| R2-start | a workflow or CI script that starts `lastdbd` or downloads the nightly, in a file with no `lastdb dev` |
| R3-vendor | a vendored SDK folder (`vendor/lastdb-app-sdk`). Includes Rust client and API source trees |
| R3-pin | an SDK import without a runtime pin, mismatched lockfile, unpaired Rust release or invalid generated-client descriptor |
| R1-transport | a literal app route passed to a transport in source code |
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

## SDK inventory

Run with Python 3.11+ on a clean checkout. The action emits the
`sdk-inventory` JSON output and includes it in the summary. A failed parse
is a finding and produces no inventory. Source counts do not establish an
installation or prove client compatibility. Keep the product gates for that.

- Use exact `@lastdb/app-sdk` production dependencies in the root package
  with a text Bun or npm lock. Both the root request and the registry entry
  must agree, with SHA-512 integrity.
- Each app Cargo manifest that uses the SDK needs its own lock. Use a
  crates.io `=X.Y.Z` client. Pin any direct API dependency to the contract
  the client requires. For example, client 7.10.0 requires API crate 7.9.0.
  The lock must contain one checksummed copy of each with the dependency
  edge between them. Cargo validates the published requirement during the
  locked build. Client-only apps can use the transitive API. The weekly
  candidate version applies to the client. Report the API crate separately.
- For generated Python, track the full generator SHA, output and API in
  `lastdb-python-sdk.json`. Keep the byte-for-byte generator check in app CI.
  A CLI-only app can have an empty SDK map. An app helper installed from a
  signed registry dependency is separate from the runtime SDK.
- Each declared skill must have a tracked, nonempty `skills/<name>/SKILL.md`.
  The weekly review tracks missing declarations separately.

This is static analysis. It checks literal imports, recognizable SDK
directories, generated-file markers and direct transport calls. Review
computed routes and renamed copies separately. Use a line-specific exception
for a CI-only import supplied by a verified release, with its reason on the
preceding line. Runtime dependency pins and lockfile validation always apply.

## Weekly SDK review

Run the following from a trusted operator checkout of this repository,
with clean app checkouts named after their repositories. Keep the report
outside Git. This is an operator command. App CI reads only its own source.

```sh
python3 app-ci-rules/review.py --baseline "$CORE/contracts/sdk-baseline.json" \
    --candidate "$SDK_VERSION" --github-owner "$OWNER" \
    --expect "$ACTIVE_APP_IDS" "$APPS"/*
```

Use the active app IDs from the inventory as a comma-separated list.
Pass the directories of active apps only. Report tool and historical CI
fixtures separately. Omit `--github-owner` for a local manifest and lock
review with runtime evidence marked unknown. The optional online mode uses
`gh` to read CI metadata for the exact commit. No app code is invoked.

The command outputs JSON and returns 1 until the cohort matches exactly,
the apps target the requested API, all registry client pins equal the candidate,
skill declarations are present, and required CI plus the actual nightly and
stable commands passed. A neutral stable wait or an unavailable run is
unconfirmed. An older pin at or above the guide baseline is an upgrade
candidate, not proof of an incompatible app.

Each Monday select one SDK version with verified public downloads for all
three packages. Check provenance and the released App API before running the
comparison. For an urgent fix, repeat immediately. Use existing update PRs
and their product runs. Keep the previous starter through partial rollout.
Compare each signed installation's skill count and SHA to that revision's
source inventory separately. The report cannot promote or publish anything.
After review, change the baseline, scaffold, guides and examples together.
