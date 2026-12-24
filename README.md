<p align="center">
  <img src="docs/overseer-avatar.svg" alt="Overseer avatar" width="140" />
</p>

<h1 align="center">Overseer</h1>

<p align="center">
  <strong>Local multi-agent CLI orchestrator</strong> that unifies your existing AI coding subscriptions —
  <strong>Claude Code</strong>, <strong>OpenAI Codex</strong>, and <strong>Google Antigravity</strong>
  (plus a pluggable adapter interface for any other CLI) — into a single terminal session with automatic
  <strong>5h + weekly quota balancing</strong>, <strong>live failover</strong>, and <strong>mandatory cross-review</strong>.
</p>

<p align="center">
  <em>Zero external Python dependencies · 100% standard library · Python 3.10+ · MIT</em>
</p>

<p align="center">
  <img src="docs/overseer-demo.png" alt="Overseer CLI terminal demo showing quota balancing, live activity, and mandatory cross-review" width="100%" />
</p>

---

## Why Overseer?

If you pay for multiple AI coding subscriptions instead of raw API tokens, switching between CLIs by hand breaks your flow:
- One provider hits its 5-hour or weekly cap while another sits idle.
- Switching tools mid-task means losing conversation memory and uncommitted diff context.
- Letting the same model implement *and* review its own code creates blind spots.

Overseer wraps your installed CLIs into one local orchestrator:

1. **5h + Weekly Quota Balancing:** Reads live usage from Claude Code, Codex, and Antigravity, computes a composite `balance_score` combining 5-hour headroom and weekly headroom, and picks the provider with the most breathing room. A turn uses the last reading of Antigravity, up to 10 minutes old, while a new one is fetched in the background; `overseer quotas` and `/quotas` wait for it. A provider without usage data is used last.
2. **Transparent Failover & Recovery:** Keeps unified cross-provider memory in `.overseer/session.json`. If a provider hits a rate limit (`429`) mid-turn, Overseer snapshots uncommitted changes into a recovery patch, builds a compact handover prompt, and resumes seamlessly on the next provider. A provider whose login failed is left out in the same way, but only for a minute.
3. **Mandatory Cross-Review:** In autonomous loop mode (`overseer continue`), whoever implements a commit **never** reviews it — Overseer commits locally, runs your configured `verify_command` (e.g., `pytest`, `npm test`), dispatches a blind review to a *different* provider, sends rejections back to be fixed (a limited number of times, then it pauses), and pushes, when `auto_push` is on, only after tests and review pass. The only exception is [solo mode](#solo-mode), which you turn on yourself.
4. **Natural Chat + Real-Time Steering:**
   - Direct prompts get a natural answer, without task-report boilerplate. The role is `chat` unless the text clearly asks for another one (a review, a screenshot, an exploration); `/role` pins it. When the role taken from your text is a read-only one, Overseer says so as the turn starts. A prompt is one turn: what it changed stays uncommitted, and Overseer names the files and the command that goes on from there (`/continue`, or `overseer continue` from the shell). A request that says not to edit anything runs with a read-only role, unless it orders an edit next to that ("don't change anything, just fix the typo"). "Don't touch the code" does so only when the rest asks for an answer, not for other work ("translate the README, don't touch the code"). When you steer a direct prompt, its access follows the steer: "ok, now fix it" lets it write, "don't change anything" stops it from writing. A role that you pinned stays. A text pasted at the prompt or while an agent works is one prompt, whatever number of lines it has. Pasted while Overseer does something else, such as reading the quotas, each line is a prompt, as if it had been typed.
   - While a worker runs, type `/steer <msg>` (or `!<msg>`) to **redirect immediately mid-turn** (cancels the running worker, snapshots any partial work, and restarts with your new direction at highest priority), or type a normal prompt to queue it for the next step.
   - Live commands (`/steer`, `/pause`, `/resume`, `/stop`, `/status`, `/quotas`, `/queue`, `/switch`, `/solo`, `/decisions`, `/answer`, `/help`) work while an agent runs. A line that starts with `/` is never sent to an agent, not from the shell either (`overseer /pause` is an error). A loop started in the background (`overseer continue "..." &`) leaves the keyboard to the shell. In the REPL, `Ctrl+C` cancels the active turn, drops the queued prompts, and returns to the prompt.
5. **Readable Live Activity & Responsive UI:** Shows what each agent does while it works. Summarizes raw shell calls into short labels (`Running test suite`, `Checking git diff`, `Inspecting ...`), wraps agent thoughts cleanly, and adapts the banner and single-line spinner to both desktop and narrow mobile terminals.

---

## Installation

Requires Python 3.10+ and at least one supported CLI installed in your `PATH` (`claude`, `codex`, or `agy`).

Developed and tested on macOS, with every Python from 3.10 to 3.15. Linux should work, but the test suite has not run there yet. Windows is not supported: use WSL, which is Linux to Overseer.

```bash
# Install with pipx (recommended)
pipx install .

# Or editable install in a virtualenv
pip install -e .
```

Verify your environment:

```bash
overseer doctor
overseer quotas
```

---

## Quick Start

```bash
# Start interactive orchestrator session
overseer

# Run a single prompt directly
overseer "Explain how authentication works in this repo"

# Start continuous autonomous loop (commit -> verify -> cross-review)
overseer continue "Work through docs/plan.md task by task"

# The same with one provider only, which also reviews its own work
overseer --solo claude continue "Work through docs/plan.md task by task"

# Generate a starter overseer.json in your repo
overseer init

# Help for one command
overseer help continue
```

Exit codes: `0` success; `1` failure, pause, or another Overseer already running in the repository; `2` wrong usage, invalid configuration, or a refused answer; `130` for `Ctrl+C`; `128 + signal` when a signal ends Overseer (`143` for `SIGTERM`), after it stops the agent, git, or verify command that was running, with the processes these started, except one that detached itself as a daemon. `/stop`, `/steer`, and the timeouts do the same.

### Interactive Commands

| Command | Description |
|---|---|
| `/continue [goal]` | Start continuous autonomous loop with verification and cross-review |
| `/quotas` | Show 5h + weekly quota usage and current routing |
| `/roles` / `/role [name\|auto]` | List or pin specialist profiles (`chat`, `implement`, `implement_strong`, `review`, `re_review`, `final_review`, `visual`, `explore`, `investigate`) |
| `/switch [<provider>\|auto]` | Pin a preferred provider (`claude`, `codex`, `antigravity`, or a registered one) or return to automatic balancing. Pinning a provider whose login failed also tries it again at once |
| `/solo [<provider>\|off]` | Let one provider work alone and review itself, turn that off, or show whether it is on. See [solo mode](#solo-mode) |
| `/decisions` / `/answer <id> <option> [note]` | View or answer pending human decisions in `.overseer/decisions.json`. An option of several words needs no quotes |
| `/steer <msg>` / `!<msg>` | Redirect the active worker immediately mid-turn (cancels current run, preserves partial work, pivots right away) |
| `/pause` / `/resume` / `/stop` | Pause after the current step, cancel the pause, or stop the active turn and the loop now |
| `/queue [clear]` | Show or drop the prompts waiting for the next step |
| `/status` / `/clear` / `/new` / `/help` / `/exit` | Inspect state, redraw banner, reset session memory, list the commands, or exit |

### Solo mode

With only one provider at hand, or only one with quota left, the loop pauses at its first review, because nobody reviews their own work. `/solo claude` at the prompt, or `--solo claude` in the shell, changes that:

- Only that provider works. No other one takes over, not even when it hits a limit: then the turn pauses.
- A new, read-only session of the same provider reviews each commit. It does not get the conversation in which the work was done. When the review starts, and when it approves, Overseer says that the author did it. The verify command runs as always.
- It is weaker than a cross-review: a model tends to miss its own mistakes.
- It lasts until `/solo off`, `/new`, or the end of that Overseer, and is written to no file: `overseer.json` cannot turn it on, and neither can an agent for the next run.
- What another provider rejected in an earlier run is reviewed again by the one that works alone, and Overseer does not tell it what was found then. Read those findings before you turn solo mode on.
- When you type `/solo off` while a provider reviews its own work, that review does not count.

---

## Configuration (`overseer.json`)

Overseer works out of the box with zero configuration. To customize verification, auto-push, quota thresholds, or isolated account directories, add an `overseer.json` (or `.overseer.json`) to your repository root (see [`examples/overseer.json`](examples/overseer.json)):

```json
{
  "project_name": "My Project",
  "state_file": "docs/project-state.md",
  "verify_command": "pytest",
  "auto_commit": true,
  "auto_push": false,
  "cross_review": true,
  "five_hour_limit_pct": 80,
  "weekly_limit_pct": 90,
  "providers": {
    "claude": { "enabled": true },
    "codex": { "enabled": true },
    "antigravity": { "enabled": true }
  },
  "forbidden_email_markers": []
}
```

- **Account isolation:** set `providers.claude.config_dir` or `providers.codex.home_dir` to run this repository with another account directory. They win over the provider's `extra_env`, which wins over `CLAUDE_CONFIG_DIR` / `CODEX_HOME` / `HOME` from your shell. Leave them out to use the account of the shell. For Antigravity, set `HOME` in its `extra_env`; when that directory is inside the repository, its quota is not read.
- **Git identity:** with `forbidden_email_markers` (e.g. `["work-domain.com"]`), Overseer refuses to run, commit, or push when the Git identity matches a marker, or when Git cannot tell it.
- **Safe defaults:** `auto_push` is `false` by default. Enable it in `overseer.json` or with `--auto-push`.
- **Strict parsing:** invalid JSON, a repeated or unknown key, an unknown provider, a value of the wrong type (`"auto_push": "false"`), a file that cannot be read, or having both file names stops Overseer with an error instead of silently falling back to the defaults. `state_file`, `agent_files`, and `decisions_dir` must stay inside the repository. An `agent_files` path that does not exist gives a warning, in `overseer doctor` and at the first turn.
- **Verify command:** it runs in a shell at the repository root, without a terminal, and is stopped after `verify_timeout_seconds` (default 1800). It may use `{plan}`, the Markdown file of the repository that the goal names, and `{task}`, the task number that the goal names (`task 3`). An instruction you give while the loop runs counts before the goal. When the goal names no task ("task by task"), the agent's reply supplies `{task}`, but only if it names exactly one. Overseer prints the task and where it came from. When a value is missing, or the goal names several tasks ("tasks 2 and 3", "task 2-4"), the loop pauses instead of running a broken command.
- **Claude quota file:** Claude's usage is read from `usage.json` inside its config directory. Something has to write that file (for example a statusline script that saves the `five_hour` / `seven_day` usage it receives). Without it Claude has no quota data and is chosen only when no provider with known headroom is available, or when you pin it with `/switch claude`.

### What Overseer does on your machine

Read this before the first run:

- **Agents run without permission prompts.** Overseer starts `claude` with `--permission-mode bypassPermissions` for every role that may write (including a plain prompt) and `agy` with `--dangerously-skip-permissions` for every role, reviews included. `codex` runs in the sandbox of the role (`read-only` for reviews), unless you set `OVERSEER_CODEX_SANDBOX` in your environment, which applies to every role. Run Overseer only in repositories, and on machines, where you would let an agent run commands unattended.
- **`overseer.json` is code.** Its `verify_command`, provider binaries, and `extra_env` are used when you start a turn, so read it before running Overseer in a repository you do not trust, as you would read a Makefile. A turn runs the `binary` you name there, also one inside the repository, or the CLI found in the `PATH` of its `extra_env`; when that `PATH` does not have it, the one in yours. `overseer doctor` and `overseer quotas` run no executable that lives inside the repository, unless the repository is your home directory or contains it; the usage of an `agy` that only a turn may run is not read.
- **The gate fails closed.** In the autonomous loop a commit is pushed only after the verify command (when configured) passed and the reviewer ended its reply with `OVERSEER_REVIEW: APPROVED`. A reviewer that crashes, times out, is stopped, changes the working tree, or gives no verdict line is a non-approval: the loop pauses and the commit stays local. A `git` that stops answering during the loop is a failure too. `--no-review` skips the review, not the verify command.
- **What was not approved stays pending.** A rejected commit is remembered per branch, and the next review covers it too, so it does not go up along with a later approved commit. That also holds after you amend, rebase, cherry-pick or squash it, commit its changes anew, or take only some of its files, on any branch and in any worktree of the repository: Overseer recognises it by its author and author date, and by each file it changes with the content it left there. A commit of your own that gives one of those files exactly that content is reviewed too. An approval of some of its files does not release the others. On another branch, with other content in every file or under other names, it counts as your own commit. A rejected commit is forgotten once it is approved together with a later commit that fixes it: if you then take only the first of the two to another branch, it goes up without a review. What is already on the default branch of the remote, such as a merged pull request, waits no more; your clone has to know which one that is, and `git remote set-head origin --auto` tells it. What reached another branch of the remote in another form, such as a squash, is reviewed once more when it comes to one of yours. When it was approved there only with a fix on top, in the same files, that happens on each new branch from there; a fix in other files is not noticed. A commit that you make of what an agent left uncommitted, before anybody approved that work, waits too, if you run the next loop on the same branch. With a date from before that work, which a rebase can give it, it waits only when it has a file exactly as the agent left it, or deletes one that the agent deleted. Work that you put aside, with `git stash` for example, is forgotten if a loop runs before you bring it back: from then on it counts as yours. Your commit also waits when you renamed a new file of the agent first: if one is gone, and you committed another new file or put one with its content or its name in the place of a file that was there. When Git does not answer a question about what waits, the loop pauses and nothing is pushed. The record has two copies in the Git directory (`overseer-gate.json` and `overseer-pending/`), used when `.overseer/` is deleted or put back to an old version. If the record and its first copy are there but damaged, the next review covers everything that is not on the remote yet, and Overseer warns that the reviewer may be one of the authors; when there is no remote branch to compare with, the push is refused. If all three were deleted, it is like a first run: a rejected commit cannot be told from one of yours, so it is not reviewed again and goes up with the next approved push, which lists it among the commits that no agent made.
- **Each worktree has its own Overseer, and they know what waits in the others.** What was rejected in one worktree is reviewed when it comes to another. An approval there does not settle it where it was rejected: there it waits until it is approved or pushed. When a worktree is removed, the next loop in another one takes over what was waiting. What was committed since a turn began in another worktree counts too while that turn has not ended, because it still runs or because Overseer was killed there. After a kill, run the loop there once, or remove that worktree: until then, what you commit on a branch that no other worktree had checked out when that turn began counts as the agent's. If you deleted the branch of that turn too, so does all that you committed since on any branch, because what the branch had cannot be told any more. What an agent commits in a worktree that was there before its turn counts as yours: let each worktree have its own loop. When two loops run at the same time, what the agent of one commits in a worktree that it made itself counts as the work of both if the turn of the other ends first. With two different providers and no third one, nobody is left to review it: the loop pauses, and you review and push it yourself. If neither the record of another worktree nor its copy can be read, the next review covers everything that is not on the remote yet; if that happens while a loop runs, the loop pauses. An Overseer older than 0.4 does not look at what waits in the others.
- **Nobody reviews their own work.** Every provider that wrote part of what is waiting for approval is left out of the review, including when the chosen reviewer hits a limit and Overseer fails over. With no other provider available, the loop pauses. In [solo mode](#solo-mode), which only you can turn on, the provider that works alone reviews its own work too. A commit with a file exactly as one that waits left it, such as the same generated lockfile, counts the authors of that one too.
- **Automatic commits take only what the agents changed.** Uncommitted work that was already there stays as it is. A file that an agent stops tracking (`git rm --cached`) leaves the repository and stays on disk; Overseer names it when Git does not ignore it. When its content also changed, or the same commit adds that content under another name, it may have been moved, with a file put back in its place: then it stays in the repository, with what is on disk, and Overseer names it. A commit takes a file whole, so when you and an agent both changed one, whether you did it before or after its turn, the loop pauses before the commit and names it: take your edits out if they must stay yours, or run the loop again to let the files go in as they are then. An edit that you make after that pause is asked about again, and so is a file from which you took your edits out, once. The loop also asks when you committed the agent's version of a file with changes of your own and then went on editing it, because that looks the same as a commit of only a part of it. A file of yours that an agent moved is asked about too, also when the agent committed it or changed it, but not when it has both another name and other content by then. The questions file of a `decisions_dir` goes in without asking, because both sides are meant to change it; the one with your answers is never committed by Overseer. An edit that you make while an agent works, in any file, cannot be told from the agent's. The verify command and the hooks of Git may change files too, as a formatter does, and what you change while they run cannot be told from that: it all stays uncommitted. Once an agent changes one of those files again, the commit that takes the file carries it, with a warning. If an agent commits by itself, or a hook adds files, and the commit has files that you had not committed when the loop started, or that only the verify command had changed by then, the loop pauses before verify, review, and push and names them; running it again lets them go along. A new directory that is a Git repository of its own is left out, with a warning. A step that did not finish (stopped, blocked, or waiting for you) is not committed. If Overseer is killed during a turn (`kill -9`), the agent may go on working: the next run stops it, with what it started, and says so. When only processes that the agent left behind are still running, it does not touch them. It then counts everything that changed since that turn began as the agent's, your own edits and commits included, and names the files. A new branch that you start from the remote does not bring in the commits that were there before that turn.
- **Pushes go to the branch you are on**, in the remote your Git configuration names for it (`origin` when it names none). Only the approved commit is pushed, without tags and never with `--force`. The push is refused if that destination changed after the loop started. When an agent switches branches, only a branch that did not exist before, here or on the remote, gets the push; for any other, the approved commit stays local until you run the loop on that branch. Commits of your own that were not on the remote yet go along, and Overseer says how many. On a detached `HEAD`, without a remote, or when the push fails, the loop pauses with exit code 1; an approved commit whose push failed is pushed again at the start of the next loop.
- **The gate is not a security boundary.** Agents run as you, with your credentials, and can run `git push` themselves.
- **State lives in `.overseer/`** (prompts, answers, session memory, logs), readable only by you and ignored by Git. If Git tracks these files already, because an older version committed them, Overseer warns with the command that stops it. Old turn files are removed as new ones arrive. When an agent cleans the repository (`git clean`), the session memory, the questions, and your answers are put back; so is an answer that an agent erases during the turn in which you gave it, with its question when the agent deleted the file. Overseer says so, and also when the agent took out a question that you answered during the turn. In a `decisions_dir` of your own, a question whose answer the agent had to apply does not come back when it deletes the file; Overseer tells you which one and what you had answered. Only one Overseer runs in a worktree at a time; `overseer status` tells a lock in use from a stale one.
- **The Pending Decisions page** listens on `127.0.0.1` only. Answering requires the token in the URL that Overseer prints, which the browser tab keeps when you reload; other processes on your machine can read the page. A decision without options is answered in writing. An answer belongs to the question it was given to: when an agent changes the question, it is open again, and a page that still shows the old one asks you to reload.

---

## Plugging in Custom CLI Agents

Any CLI agent can be registered by subclassing `ProviderAdapter` and calling `register_provider`:

```python
from overseer.providers import ProviderAdapter, register_provider

class MyAgentAdapter(ProviderAdapter):
    name = "my-agent"

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
        return ["my-agent-cli", "--prompt-file", str(prompt_path), "--output", str(out_path)]

register_provider("my-agent", MyAgentAdapter)
```

---

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

The tests use fake agents only, and ignore your Git configuration and your provider accounts.

---

See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.

## License

[MIT](LICENSE)
