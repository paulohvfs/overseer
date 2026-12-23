# Changelog

What changed for people who use Overseer. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/): while the major version is 0, a minor version may change behavior.

## [0.3.1] - 2026-12-23

### Changed

- A turn no longer waits for `agy usage`, except when it was never asked for, or not in the last 10 minutes. It uses the last reading while a new one is fetched in the background, so an `agy` that hangs does not cost 20 seconds every minute. `overseer quotas` and `/quotas` still wait for the numbers of now.
- When `agy usage` fails, its last reading serves for up to 10 minutes, marked as stale.
- Overseer says when a prompt runs with a read-only role because of how it was worded, and how to change that.
- A file that an agent stopped tracking (`git rm --cached`) stays in the repository when its content also changed, or when the same step adds that content under another name, because it may have been moved. Overseer did this without a word, and now names the file.

### Fixed

- With `decisions_dir`, an answer that the agent had to apply disappeared without a word when it deleted the questions file. Overseer now tells you which one it was and what you had answered.
- An answer given while an agent worked, or changed after the agent had got it, disappeared without a word when the agent deleted the questions file. The question and the new answer now come back for the next turn. When the agent only took the question out of the file, Overseer tells you that it may not have seen your answer.
- What an agent was doing could be shown twice when its log was started again at the moment Overseer read it.

### Known limits

- Tested on macOS, with Python 3.10 to 3.15. Linux should work, but the test suite has not run there yet. Windows is not supported: use WSL.

## [0.3.0] - 2026-12-23

A full review of the program. Most of it makes the gate do what the README promises: work that was not approved does not reach the remote, and your own work stays yours.

### Before you upgrade

- **Pushes go to the branch you are on.** Before, `auto_push` sent every approved commit to `default_branch` (`main` unless configured), whatever the current branch was. `default_branch` no longer does anything and can be removed from `overseer.json`.
- **Configuration errors stop Overseer.** Invalid JSON, a repeated or unknown key, an unknown provider, a value of the wrong type, or having both `overseer.json` and `.overseer.json` now ends with exit code 2. They used to be ignored in silence.
- **A failure is a failure.** A paused or failed loop, and a refused push, exit with 1. Usage and configuration errors exit with 2, and signals with `128 + signal`.
- **The review needs an explicit verdict.** Any reply without a clear rejection used to count as approval, also when the reviewer had crashed. Now only `OVERSEER_REVIEW: APPROVED` approves.
- **Every author is left out of the review,** not only the last one. With no other provider available, the loop pauses.
- **A detached HEAD with `auto_push` pauses** instead of pushing.
- **Answering on the Pending Decisions page needs the link that Overseer prints.** Opening the bare address only shows the questions.

### Added

- A rejected commit is remembered per branch and included in the next review, also after you amend, rebase or cherry-pick it, on any branch, delete `.overseer/`, or Overseer is killed.
- An approved commit whose push failed is pushed at the start of the next `overseer continue`.
- A text of several lines, pasted at the prompt or while an agent works, is one prompt.
- `overseer help <command>`, and a hint when a command is mistyped.
- A written answer for a decision that has no options.
- Warnings when your own commits go along with a push, when a file that you also changed is committed, when a commit takes a file out of the repository that stays on disk, and when an agent file is missing.
- This changelog.

### Changed

- Automatic commits take only what the agents changed. If an agent commits files that you had left uncommitted, the loop pauses.
- When an agent switches branches, only a branch that did not exist before gets the push. Tags are not pushed.
- `/stop`, `/steer`, `Ctrl+C`, signals, and timeouts end everything the agent started, not only its own process.
- A failed login blocks a provider for one minute instead of thirty, and `/switch` to it tries again at once.
- `/switch`, `/quotas`, and the banner show the provider that will really run.
- `{plan}` comes from the goal. `{task}` does too, and comes from the agent's reply only when the goal names no task and the reply names exactly one. A goal with several tasks ("tasks 2 and 3") pauses the loop.
- A request that says not to edit, and orders no edit, runs without write access. A steer can give that access or take it away.
- `overseer doctor` and `overseer quotas` run no executable that lives inside the repository.
- `.overseer/` is readable only by you.

### Fixed

- `STATUS: BLOCKED` followed by a reason was taken for success.
- A commit hook that added files left changes staged that undid them.
- An agent's `git rm --cached`, a rename that only changes case, and a directory replaced by a link were left out of the commit, made it fail, or gave a wrong one.
- An answer could be recorded for another question after the page was out of date, or lost when an agent cleaned the files.
- Two Overseers could run in the same repository, and an old lock could block it for good.
- Quotas could be read from another account than the one that runs.
- A prompt line of 1024 characters or more could not be sent on macOS.
- Control sequences in an agent's output could change the terminal, and a link could hide its real target.

### Known limits

- After `kill -9`, the agent that was working may go on by itself. What it does after the next run starts is not recognized as its work.
- The record of rejected commits is kept per worktree.
- Tested on macOS only.

## [0.2.0] - 2026-12-22

This version still calls itself 0.1.0 (`overseer.__version__`, and the package that pip installs).

### Added

- Live commands while an agent works: `/steer <msg>` or `!<msg>` to redirect it, `/pause`, `/resume`, `/stop`, and `/queue`. Any other text waits for the next step.
- Pending Decisions: a local page, `/decisions`, `/answer`, and `overseer answer`.
- `{plan}` and `{task}` in `verify_command`, and `agent_files` to give a role its own instructions.
- The thoughts and tool calls of Antigravity are shown while it works.

### Changed

- Responses are drawn in blocks with a colored side bar, and links are clickable in terminals that support it.
- Overseer owns `git commit` and `git push`: agents are told to leave both to it.

### Fixed

- `overseer decisions` shows translated option and note fields.

## [0.1.0] - 2026-12-22

First public release: an interactive session, single prompts, and an autonomous loop that balances work across Claude Code, Codex, and Antigravity by their 5-hour and weekly quotas, with verification, cross-review, failover, separate account directories, and custom CLI agents.

[0.3.1]: https://github.com/paulohvfs/overseer/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/paulohvfs/overseer/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/paulohvfs/overseer/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/paulohvfs/overseer/releases/tag/v0.1.0
