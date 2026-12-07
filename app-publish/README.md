# app-publish

Composite action to publish a LastDB app from CI using a delegated CI publish key (`LASTDB_PUBLISH_KEY`, minted with `lastdb app publish-key create --app <app_id>`).

- Requires no running `lastdbd` daemon and no local node identity or home credentials.
- Verifies optional `main`-tip currency and required check-run status before downloading the verified `EdgeVector/lastdb` nightly CLI.
- When `skip-if-unchanged` is `"true"` (the default for automatic post-CI runs), checks the live registry listing for the target channel and skips cleanly if `lastdb-app.json`'s `version` is already listed (avoiding HTTP 409 failures on docs/CI commits without a version bump).
- Works for both `public` and `private` apps without exposing private list prefixes in logs.
- Apple silicon macOS runner required (`runs-on: macos-15`).
- Publishing with a `prod` `LASTDB_PUBLISH_KEY` requires no extra endpoint configuration. When targeting `dev`, provide `LASTDB_DEV_ENVIRONMENTS_JSON` (either in `env` or via the `dev-environments-json` input, matching `EdgeVector/lastdb#2269`) or `LASTDB_REGISTRY_API_URL`.
