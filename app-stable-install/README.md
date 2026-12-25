# Signed stable installation for an app owner

Call this action from the app's scheduled or manually dispatched stable refresh.
Use a fresh GitHub-hosted Apple Silicon Mac, read-only contents permission and
a checkout of the default branch commit with persisted credentials disabled.
The app ID and required API come from that checkout's lastdb-app.json.

The default operation installs the promoted Homebrew formula and the signed
stable app. Homebrew must install that promoted release. A tap formula that
has moved ahead of it fails before setup or upgrade. The upgrade operation
starts on a separate clean runner with the previous signed CLI using the same
home format. It requires the same installed
app revision and a passing probe before and after update and rollback. Missing
compatible history fails the upgrade operation. Neither operation promotes a
release. The existing source product checks remain independent.

A mismatched app API reports a wait. Only a completed operation on a compatible
release returns ready=true. The revision output identifies the attested native
source for app-owned follow-up work. The workflow must check ready before using
that output. The action uses the runner's disposable home. It must never run
on a developer machine.

After installation or rollback, compare the installed receipt with both
`lastdb app skills list <app> --json` and the global discovery results. Open
each skill with `show --json` and require matching metadata and nonempty
Markdown. This action is for apps that ship skills. A missing skill set fails
the operation. The outputs `installed-sha` and `installed-skills` identify
the verified app release and count. Compare them to the source inventory
only at that same app revision. The checkout can be ahead of signed stable.
No skill content is logged or executed.
