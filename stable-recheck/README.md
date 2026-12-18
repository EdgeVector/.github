# Read public stable release metadata

Run `EdgeVector/.github/stable-recheck@<full commit>` on a hosted Linux runner
with GitHub CLI and Python 3. It uses the job token to read the public tap.
Pass `manifest: lastdb-app.json` after checking out the caller to compare the
app API. Omit the input only for a release inventory.

The action requires a promoted release, a native manifest attested by the
stable release workflow at the named main revision, a matching archive digest
and the app API at that revision. Its outputs are `tag`, `revision`, `sha256`,
`api` and `compatible`. Missing release evidence fails the action. An API
mismatch sets `compatible` to false. No download or execution of the app or
LastDB binaries occurs here. Consumers must still verify their actual download
and run their own product commands.
