# Contributing to EdgeVector projects

EdgeVector projects are open source: read them, build them, fork them and ship
them under their licenses. Changes to these repositories come from the
maintainers. The way to contribute is to **open an issue**. Tell us what is
wrong or what you need, and a maintainer opens the pull request.

This guide applies to every EdgeVector repository that has no CONTRIBUTING.md
of its own. Each repository's README says what the project does and how to run
it.

## Where to go

| You have | Go to |
|---|---|
| A bug, or a change you want | An issue in the repository concerned. If that repository has issues turned off, [open it in LastDB](https://github.com/EdgeVector/lastdb/issues/new/choose) and name the repository. |
| A question | [LastDB Discussions, Q&A](https://github.com/EdgeVector/lastdb/discussions/categories/q-a) |
| A security problem | Report it privately, as [SECURITY.md](SECURITY.md) describes |

A good issue says what you ran, what you expected and what you got, with the
exact error and the version you used. For a change request, describe the
problem you have before the solution you want. A code snippet or a diff in the
issue is welcome when it makes the point clearer. Leave out record data, keys,
recovery phrases and tokens.

## How changes land

A maintainer picks up the issue and opens a pull request that links it.
Maintainers write most changes with coding agents, and a maintainer answers for
every merge. The CI checks are the gate. There are no review bots.

### Pull requests from outside

We do not expect them, and you never need one to get a change in. They are not
forbidden, but we may close one. We may ask you to move it to an issue, or
write the change ourselves.

## Guides

- [LastDB contributing guide](https://github.com/EdgeVector/lastdb/blob/main/CONTRIBUTING.md):
  how to report a LastDB problem, how changes land, how to build and run from
  source, and the checks CI runs.
- [App developer guide](https://github.com/EdgeVector/lastdb/blob/main/docs/develop-app.md):
  how to build and publish an app on LastDB. You do not need the LastDB source
  for that. See also [lastdb.com/developer](https://lastdb.com/developer).

Everyone who takes part follows the [code of conduct](CODE_OF_CONDUCT.md). Code
or text that you put in an issue, a discussion or a pull request is offered
under the license of that repository (Apache-2.0 for EdgeVector projects).
