# Contributing to the Castwright booth

The booth is the control app for the [Castwright](https://github.com/castwright/castwright) engine. It talks to the engine only over its API, so engine changes go in that repo.

## Ground rules

- **Issue first.** Open or pick an issue before starting work, and reference it in the PR (`Closes #N`).
- **The stream stays up.** A change that lets one source, destination or plugin take down program output is a bug, however good the feature is.

## Commits

Every commit needs two things. CI checks both on every PR.

**A DCO sign-off.** By signing off you certify the [Developer Certificate of Origin](https://developercertificate.org/) — that you wrote the change, or have the right to submit it under the project's license. There's no CLA.

```bash
git commit -s -m "fix(preview): reconnect after the engine restarts"
```

Forgot? `git rebase --signoff main` fixes a whole branch.

**A [Conventional Commits](https://www.conventionalcommits.org/) subject.** Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`. Scope is optional but preferred. Releases are cut by release-please from these subjects — `feat` and `fix` show up in the changelog, so write them for a reader.

Keep commits to a single line. Context goes in the PR description.

## Branches and PRs

- Branch names: `<type>/<short-slug>` — `feat/scenes-panel`, `fix/preview-reconnect`.
- PR titles follow the same Conventional Commits format.
- PRs merge with a merge commit. No squash, no rebase.
- Runtime changes need a test plan in the PR: which rig or OS, what you ran, what you saw. If it touches the connection to the engine, include a failure-injection step: stop the engine, drop the network, then bring it back.

## License

Contributions are licensed under [AGPL-3.0-or-later](LICENSE).
