# app-api-compat

Shared helpers that compare an app's declared `app_api_version` (from
`lastdb-app.json`) with the app API plane a LastDB release serves.

LastDB binds an installed app only when the node’s `APP_API_VERSION` equals the
manifest’s `app_api_version`. Homebrew stable cuts can lag the signed DEV
nightly (and `lastdb` main). App CI therefore has two gates:

1. **Development** (required for merges): newest LastDB — signed DEV nightly, or
   a build of `lastdb` main. A mismatch fails the job.
2. **Release** (blocks promotion / publishing only): Homebrew stable. When
   stable’s app API is behind the app’s declaration, CI reports
   `waiting for stable: needs X, stable has Y` and exits as a neutral success
   without promoting. When stable catches up, qualification and promotion run
   as before.

`lastdb-node` and `app-promote-stable` call this package. Apps declare the
requirement with the existing `app_api_version` field; no extra field is added.
