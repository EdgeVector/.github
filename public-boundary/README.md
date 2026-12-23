# `public-boundary`

Enforces open/closed-source boundary and GitHub Actions supply-chain rules on public `EdgeVector` repositories (also invoked automatically by `EdgeVector/.github/generated-evidence` when `github.event.repository.private == false`):

- **`unpinned-action`**: Every external `uses:` step in `.github/workflows/*.{yml,yaml}` and composite `action.{yml,yaml}` files must pin a 40-character lowercase commit SHA (`@[0-9a-f]{40}`).
- **`checkout-persist-credentials`**: Every `actions/checkout` step in a public repository must set `persist-credentials: false` (unless documented with `# public-boundary-ok: <reason>`).
- **`tarball-sdk-dependency`**: `package.json` manifests must consume `@lastdb/app-sdk` from npm rather than raw GitHub release `.tgz` URLs.
- **`dev-cloud-endpoint`**: Rejects hardcoded DEV cloud/registry endpoints and retired domains.
- **`developer-home-path`**: Rejects hardcoded local `/Users/<developer>` paths.
- **`private-repo-reference`**: Rejects clickable GitHub URLs to private/archived `EdgeVector` repositories across the tree and newly added references in `--base..--head` diffs.
- **`hardcoded-sibling-app-path`**: Rejects newly added hardcoded sibling app directory paths under `lastdb-apps/<app>/` in product source (`src/`, `crates/`, `lib/`, `bin/`).
- **`internal-process-note`**: Rejects internal process notes in tracked text: a
  maintainer's first name, the id of a private record (a `decision-`, `design-`,
  `papercut-`, `closeout-`, `checkpoint-` or `reference-` id that carries a date), and
  mentions of one particular install or user of the alpha. State the rule itself, or point at a
  public doc. A line that must keep one takes `public-boundary-ok: <reason>`.

Base-branch policy exemptions (read exclusively from `--base`, never self-granted by a candidate PR) live in `.github/public-boundary-policy.json`:

```json
{
  "allow": [
    {
      "path": "scripts/lints/protocol_pin/github_source.py",
      "rule": "private-repo-reference",
      "reason": "Internal protocol pin check against deployed storage revision"
    }
  ]
}
```
