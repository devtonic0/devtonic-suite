# Contributing to devtonic-suite

## Start with a ticket

Search [issues](https://github.com/devtonic0/devtonic-suite/issues) and open pull requests. Use [the bug or feature form](https://github.com/devtonic0/devtonic-suite/issues/new/choose) to describe the workflow, expected behavior and smallest reproducible example. Say which OS, app version and runtime you used. For a larger feature or data-format change, agree on the behavior in the issue before building. Security reports go through [private disclosure](SECURITY.md), not Issues.

## Open a pull request

1. Fork this repository, clone your fork and branch from the latest `main`. Use a descriptive name such as `fix/project-switch`.
2. Reproduce the problem with a failing regression test. Use a temporary directory, fixture account names and fake credentials. Do not run tests against a real profile.
3. Keep one behavior change per PR. Match existing conventions and update the relevant docs. Avoid unrelated formatting, generated bundles and installer binaries.
4. Run the checks below. Check `git diff --check` and the list of files before committing. Never include secrets, session data, personal machine paths, release certificates or raw screenshots of a real workspace.
5. Push your branch to your fork and open a PR against **devtonic0/devtonic-suite:main**. Link the issue with `Closes #123`. Fill out What, Why, How tested and Docs. Note untested platforms and any migration or rollback steps. For a UI change include a redacted before/after or short recording.
6. Resolve review feedback on the same branch. Maintainers merge after checks pass. Contributions are under the repository's MIT license.

## Checks

Run `python -m unittest discover -s tests -v` and `python -m pip wheel --no-deps .` in an isolated environment. A display runs the Tk test; use `xvfb-run -a` on a headless Linux host, or set `SUITE_TEST_GUI=1` on an interactive Mac/Windows desktop. Verify a new conversation, project switching and stopping a turn. Keep the GUI free of direct shell launches, server listeners and credential management.
