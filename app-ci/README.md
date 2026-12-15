# Shared LastDB app CI

Reusable GitHub Actions workflows that every EdgeVector LastDB app should call.

| Workflow | Path | Role |
|---|---|---|
| **App LastDB gates** | [`.github/workflows/app-lastdb-gates.yml`](../.github/workflows/app-lastdb-gates.yml) | Development gate (newest signed DEV nightly) + release gate (Homebrew stable with waiting-for-stable) |
| **App publish** | [`.github/workflows/app-publish.yml`](../.github/workflows/app-publish.yml) | Publish to `next`, then qualify/promote on Homebrew stable |

Supporting composites: `lastdb-node`, `app-publish`, `app-promote-stable`, `app-api-compat`.

## Dual gates

1. **Development (required for merges):** `channel: nightly`. A mismatch between the app’s `lastdb-app.json` `app_api_version` and the release’s `APP_API_VERSION` fails the job.
2. **Release (blocks promotion only):** `channel: stable`. When stable is behind, CI prints `waiting for stable: needs X, stable has Y` and succeeds without running the product command or promoting. When stable catches up, qualification and promotion run automatically.

No new manifest field: use the existing `app_api_version`.

## Thin caller examples

Pin every `uses:` line to the same full 40-character commit of `EdgeVector/.github`.

### Product gates

```yaml
jobs:
  lastdb-gates:
    uses: EdgeVector/.github/.github/workflows/app-lastdb-gates.yml@<sha>
    with:
      command: bash scripts/product-operations.sh
      bun-version: "1.3.14"
      required-job-name: lastdb-gates-required
```

### Publish + promote

```yaml
name: Publish app
on:
  workflow_run:
    workflows: [ci-required]
    types: [completed]
    branches: [main]
  workflow_dispatch:
    inputs:
      channel:
        type: choice
        options: [auto, next, stable]
        default: auto

jobs:
  publish:
    if: ${{ (github.event_name == 'workflow_run' && github.event.workflow_run.conclusion == 'success' && github.event.workflow_run.head_branch == 'main') || github.event_name == 'workflow_dispatch' }}
    uses: EdgeVector/.github/.github/workflows/app-publish.yml@<sha>
    with:
      checkout-ref: ${{ github.event.workflow_run.head_sha || github.sha }}
      publish-next: ${{ github.event_name == 'workflow_dispatch' && (inputs.channel == 'auto' || inputs.channel == 'next') || github.event_name == 'workflow_run' }}
      promote-stable: ${{ github.event_name == 'workflow_dispatch' && (inputs.channel == 'auto' || inputs.channel == 'stable') || github.event_name == 'workflow_run' }}
      require-main-tip: ${{ github.event_name == 'workflow_run' }}
      require-check-name: ci-required
    secrets:
      publish-key: ${{ secrets.LASTDB_PUBLISH_KEY }}
      source-app-id: ${{ secrets.EDGEVECTOR_APP_ID }}
      source-app-private-key: ${{ secrets.EDGEVECTOR_APP_PRIVATE_KEY }}
      source-token: ${{ secrets.APP_SOURCE_TOKEN || secrets.APP_SOURCE_READ_TOKEN || secrets.GH_PAT }}
```

App-specific source checks (`scripts/ci.sh`, versioning, CodeQL, iOS, …) stay in the app repo.
