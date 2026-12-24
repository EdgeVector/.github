# app-publish

Composite action to publish a LastDB app from CI using a delegated CI publish key (`LASTDB_PUBLISH_KEY`, minted with `lastdb app publish-key create --app <app_id>`).

- Requires no running `lastdbd` daemon and no local node identity or home credentials.
- Verifies optional `main`-tip currency and required check-run status before downloading the verified `EdgeVector/lastdb` nightly CLI.
- When `skip-if-unchanged` is `"true"` (the default for automatic post-CI runs), checks the live registry listing for the target channel and skips cleanly if `lastdb-app.json`'s `version` is already listed (avoiding HTTP 409 failures on docs/CI commits without a version bump).
- Works for both `public` and `private` apps without exposing private list prefixes in logs.
- Apple silicon macOS runner required (`runs-on: macos-15`).
- Publishing with a `prod` `LASTDB_PUBLISH_KEY` requires no extra endpoint configuration. When targeting `dev`, provide `LASTDB_DEV_ENVIRONMENTS_JSON` (either in `env` or via the `dev-environments-json` input, matching `EdgeVector/lastdb#2269`) or `LASTDB_REGISTRY_API_URL`.

## App profile

The app profile is how the app appears in the App Registry store: the display name,
`metadata.category`, `metadata.tags` and the skills of `lastdb-app.json`. The registry keeps one
per app, and it is not part of a release. `lastdb app publish` sends it after a release is
listed. When the manifest version is already listed, the action sends no release and sends the
profile on its own (`lastdb app publish --profile-only`), so a category or tag can change
without a version bump. A private app sends none. A profile that the registry does not store is
a warning in the job, never a failed publish.

## Private next qualification

Set `qualify-private-next` to `true` to install the signed private release on
a disposable local development node, verify its exact commit, version, pinned
trust and health, then run an upgrade and verify health again. This option
requires a private manifest, a production registry key and the `next` channel.
Set `qualification-bun-version` when the app needs Bun. The qualification
process receives a clean environment without the publishing key or GitHub
credentials. Private registry metadata stays in a mode-0600 temporary store.
The local session is deleted on completion or failure. Opt in only for apps
whose install steps leave no running services in the fresh home, or whose
manifest provides an uninstall step. Qualification removes the app and its
data after verification.

An unchanged release at the same commit is qualified again using authenticated
owner metadata. A listed version at a different commit is skipped under the
existing version policy and is never reported as qualified.
