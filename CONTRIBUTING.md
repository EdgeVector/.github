# Contributing to EdgeVector projects

Thanks for helping. This guide applies to every EdgeVector repository that has
no CONTRIBUTING.md of its own.

- **Start with the repository's README.** It says what the project does, how to
  run it, and which checks CI runs.
- **LastDB itself** has a full guide: the
  [LastDB contributing guide](https://github.com/EdgeVector/lastdb/blob/main/CONTRIBUTING.md)
  covers prerequisites, building, the CI checks and release notes.
- **Building an app on LastDB?** Follow the
  [app developer guide](https://github.com/EdgeVector/lastdb/blob/main/docs/develop-app.md)
  and [lastdb.com/developer](https://lastdb.com/developer).

## Pull requests

1. Fork the repository, or push a branch if you have write access.
2. Keep each pull request to one change and explain what changed and why.
3. Open it against `main`. The required `ci-required` check must pass; a
   maintainer reviews and merges.

Do not add tests, build artifacts, logs or generated receipts. Show that a
change works with the CI results, or with the commands you ran, in the pull
request description.

## Questions, bugs and security

- Questions: [LastDB Discussions](https://github.com/EdgeVector/lastdb/discussions).
- Bugs: open an issue in the repository the bug is in.
- Security problems: report them privately, as [SECURITY.md](SECURITY.md) describes.

Everyone who takes part follows the [code of conduct](CODE_OF_CONDUCT.md).
By contributing, you agree that your contributions are licensed under the
repository's license (Apache-2.0 for EdgeVector projects).
