# edgevector-source-auth

Configures isolated Git smart HTTP authentication for `https://github.com/EdgeVector/*` repositories without touching `GH_TOKEN` in `GITHUB_ENV`.

## Why

- Git smart HTTP (`git clone` / `git fetch`) spends **0** GitHub REST API quota.
- Leaving `GH_TOKEN` untouched keeps `gh` CLI commands on the workflow's free per-repo `${{ github.token }}` pool (`1,000/hr` per repo) instead of burning personal `5,000/hr` `GH_PAT` REST quota.
- When `app-id` and `app-private-key` are configured, mints a short-lived `EdgeVector` org GitHub App installation token (`15,000/hr` org pool, scoped to `contents: read`) using only system `openssl` and Python stdlib (zero third-party action dependencies), and masks it with `::add-mask::`.
- Writes a `0600` isolated `GIT_CONFIG_GLOBAL` (`credential.helper =` + `url."https://x-access-token:<token>@github.com/EdgeVector/".insteadOf = https://github.com/EdgeVector/`) and exports `GIT_CONFIG_NOSYSTEM=1`.

## Usage

```yaml
- uses: EdgeVector/.github/edgevector-source-auth@<40-char-sha>
  with:
    app-id: ${{ secrets.EDGEVECTOR_APP_ID }}
    app-private-key: ${{ secrets.EDGEVECTOR_APP_PRIVATE_KEY }}
    source-token: ${{ secrets.APP_SOURCE_TOKEN || secrets.APP_SOURCE_READ_TOKEN || secrets.GH_PAT }}
```
