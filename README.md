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
3. **Cross-Review:** In autonomous loop mode (`overseer continue`), another provider reviews each commit whenever one is left that did not write any of it. Overseer commits locally, runs your configured `verify_command` (e.g., `pytest`, `npm test`), dispatches a blind review, sends rejections back to be fixed (a limited number of times, then it pauses), and pushes, when `auto_push` is on, only after tests and review pass. The loop has no step limit unless you pass `--max-steps`. See also [when no other provider is left](#when-no-other-provider-is-left).
4. **Natural Chat + Real-Time Steering:**
   - Direct prompts get a natural answer, without task-report boilerplate. The role is `chat` unless the text clearly asks for another one (a review, a screenshot, an exploration); `/role` pins it. When the role taken from your text is a read-only one, Overseer says so as the turn starts. A prompt is one turn: what it changed stays uncommitted, and Overseer names the files and the command that goes on from there (`/continue`, or `overseer continue` from the shell). A request that says not to edit anything runs with a read-only role, unless it orders an edit next to that ("don't change anything, just fix the typo"). "Don't touch the code" does so only when the rest asks for an answer, not for other work ("translate the README, don't touch the code"). When you steer a direct prompt, its access follows the steer: "ok, now fix it" lets it write, "don't change anything" stops it from writing. A role that you pinned stays. A text pasted at the prompt or while an agent works is one prompt, whatever number of lines it has. Pasted while Overseer does something else, such as reading the quotas, each line is a prompt, as if it had been typed.
   - While a worker runs, type `/steer <msg>` (or `!<msg>`) to **redirect immediately mid-turn** (cancels the running worker, snapshots any partial work, and restarts with your new direction at highest priority), or type a normal prompt to queue it for the next step.
   - Live commands (`/steer`, `/pause`, `/resume`, `/stop`, `/status`, `/quotas`, `/queue`, `/switch`, `/decisions`, `/answer`, `/help`) work while an agent runs. A line that starts with `/` is never sent to an agent, not from the shell either (`overseer /pause` is an error). A loop started in the background (`overseer continue "..." &`) leaves the keyboard to the shell. In the REPL, `Ctrl+C` cancels the active turn, drops the queued prompts, and returns to the prompt.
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
| `/decisions` / `/answer <id> <option> [note]` | View or answer pending human decisions in `.overseer/decisions.json`. An option of several words needs no quotes |
| `/steer <msg>` / `!<msg>` | Redirect the active worker immediately mid-turn (cancels current run, preserves partial work, pivots right away) |
| `/pause` / `/resume` / `/stop` | Pause after the current step, cancel the pause, or stop the active turn and the loop now |
| `/always [on\|off]` | While the loop runs: keep it going, as `overseer continue --always` does, or let it end with this round. During a wait, `/resume` tries again at once |
| `/queue [clear]` | Show or drop the prompts waiting for the next step |
| `/status` / `/clear` / `/new` / `/help` / `/exit` | Inspect state, redraw banner, reset session memory, list the commands, or exit |

### The panel

```bash
overseer panel            # opens this repository, or the list of projects from any other folder
overseer panel ~/a ~/b    # adds these two to the list
```

![The panel of Overseer: one mascot per agent, with quotas, the current step, and a decision with its pictures](docs/overseer-panel.png)

It opens in the browser and follows the Overseer that runs in each repository. Closing it stops nothing. The browser remembers its key, so after the first time `http://127.0.0.1:4820/` is enough while the panel is open.

- **Projects:** choose one, and it opens in its own tab. The list has every repository where Overseer ran, one where it runs now, and the other repositories next to those or in folders such as `~/Projects`. Several can work at the same time, and one panel follows them all.
- **Start:** the card names [the guide of the project](#the-guide-of-a-project) and its next tasks, so that you can press Start without writing anything. Write a goal when you want something else this time, and keep it for every run if you like. The loop runs as with `overseer continue`, and goes on when you close the panel. A project without a guide has a button that asks an agent to write one, for you to read before anything runs with it.
- **Run nonstop:** a switch next to Start, and at the top while the loop runs. When nobody has quota, Overseer waits and picks up again on its own. A decision that waits for you does not stop it: the agent leaves it open and takes other work that does not depend on it, also when the plan puts that work later, so the decisions pile up until you look. When everything left needs you, after two rounds in a row without a commit it rests for 30 minutes, or until you answer a pending decision or leave a message. It ends when a round finds nothing left to do, or when you stop it. In a terminal it is `overseer continue --always`. A Mac stays awake while the loop runs, with the screen off if you like; on Linux, set the computer not to sleep.
- **As an app:** Chrome and Edge can install the panel, from the list of projects or from their own menu. It gets its icon and its own window, on a computer and on Android. A phone asks for an `https` address: see [what Overseer does on your machine](#what-overseer-does-on-your-machine). The app shows what `overseer panel` serves, so that has to be running.
- **Overview:** who works and in which role, the 5h and weekly quotas, the current command, the last turns with their verdicts, the images and sounds that wait for approval, and the pending decisions. You can pause or stop the loop. While the project's checks run no agent works: the page says so, with the time that they took before, so that it does not look like something waits for you.
- **Whose account:** each agent shows the email address of the account that it uses in this repository, when it is logged in with one. An agent that works with an API key shows none.
- **When a login runs out:** the agent shows as logged out, with the command that logs in to the account it uses here. Type it on the computer where the agents run, then press "I logged in". Until then the others go on without it, and it is tried again from time to time. Overseer never sees a password.
- **When a quota runs out:** under each quota, the time when the agent reaches its limit if it goes on as lately, or that it lasts until the reset. Lately is the last hour for the 5h window and the last day for the week, or the whole window while there are no readings from that far back. It is an estimate: a heavier step brings it closer. The limit is where Overseer stops giving work to that agent, the mark on the bar.
- **Decisions with their pictures and sounds:** a decision that is about an image or a sound shows it, with its versions side by side. Enlarge one and go from version to version in the same place, listen to each sound, choose a version of each piece, and answer. Until an agent has read an answer you can take it back.
- **What changed:** the last commits, with what each did to every file and, for an image, the one from before next to the new one. When you come back after 20 minutes or more, a card tells what was done since your last look, in the words of the agents, and stays until you close it.
- **Alerts:** the bell turns them on, for each device, and the first one comes at once to show that they work. The browser may take a minute to answer. You get a notification on your phone or computer when a decision waits, when an agent of a run needs you to log in, when a run ends without you, and when a run looks stuck: 10 minutes without a sign of the agent, one command for 30 minutes, or a third rejection in a row. They come with the page closed, while `overseer panel` runs and the computer is awake. On a phone they need the `https` address.
- **Team:** which agents build and which review, in this repository. Leave one out, let one only review, or work with a single agent. The same card turns cross-review on and off, also while the loop runs. With review off, a commit goes on when the verify command passes, and at once when there is none. An agent that is left out still answers when you write to it.
- **An agent whose plan you cancelled:** press "Retire" and it is dead: a ghost behind its gravestone, with no turns, reviews, messages or settings, in every repository that uses the same account. The others share its work, down to one that does everything. With nobody left, the loop pauses. "Insert coin" brings it back. When Claude Code or Codex itself says that the plan ended, Overseer does the same, and tries that agent again after 6 hours, or at once with `/switch <agent>`.
- **One page per agent:** what it is doing in plain words, each command with its time and result, the assets it made (with the version from before), its answer, and the skills and instructions that it reads. The summary comes from the log of the turn: no model is asked, so it uses no quota.
- **Messages:** interrupt the agent that works, or leave a message for the next step and say which agent and role should take it. When nothing runs, the message starts one turn, which commits nothing.
- **Model and effort**, per agent and role. A change applies from the next turn of that agent. `OVERSEER_CLAUDE_MODEL`, `OVERSEER_CLAUDE_EFFORT`, `OVERSEER_CODEX_EFFORT` and `OVERSEER_AGY_MODEL`, when set where Overseer runs, win over what you choose here. `--no-review` wins over the Team card, for that run.

An Overseer older than 0.7 that is still running can be watched, but it does not hear the panel until you start it again.

### The guide of a project

A guide is a document in the repository that says what is done and what comes next. Every turn gets its beginning (3500 characters), and `overseer continue` without a goal follows it.

`state_file` in `overseer.json` names it. Without that, Overseer takes the first of these that exists in the root of the repository or in `docs`, with any capitals, and says which: `PLAN.md`, `project-state.md`, `TODO.md`, `ROADMAP.md`, `next-steps.md`, `tasks.md`, `plano.md`, `estado-do-projeto.md`. The panel shows its open boxes (`- [ ] …`), or the list under a heading such as "Next", as the next tasks.

### Decisions with pictures and sounds

An agent leaves a decision for you in `.overseer/decisions.json`. To show what it is about, it adds `media`: the path of a file in the repository, a list of versions, or several pieces with their versions. An option may have `media` of its own.

```json
[{
  "id": "hero", "title": "Which outline for the hero?",
  "media": { "pieces": [
    { "id": "face", "name": "Face", "versions": [
      { "label": "Thin", "file": "art/face-thin.png" },
      { "label": "Thick", "file": "art/face-thick.png", "sound": "art/face.mp3" }
    ] }
  ] },
  "options": [{ "id": "a", "text": "Use what I chose" }, { "id": "b", "text": "Neither" }]
}]
```

The agents are told how to write one, so you do not have to ask for it.

### When no other provider is left

With one provider installed, or with quota left only on providers that wrote part of the work, the loop goes on by itself:

- One of those providers reviews the commit, in a new, read-only session that does not get the conversation in which the work was done. The one that wrote last is chosen only when no other can.
- Overseer decides this again at each review. As soon as a provider that wrote none of the work has quota again, that one reviews.
- When such a review starts, and when it approves, Overseer says that the reviewer wrote the work. The verify command runs as always.
- It is weaker than a cross-review: a model tends to miss its own mistakes. What was approved this way is not reviewed again later.
- When no provider has quota, the loop pauses.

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

- **Account isolation:** set `providers.claude.config_dir` or `providers.codex.home_dir` to run this repository with another account directory. They win over the provider's `extra_env`, which wins over `CLAUDE_CONFIG_DIR` / `CODEX_HOME` / `HOME` from your shell. Leave them out to use the account of the shell. `"config_dir": "~/.claude"` is the default account of Claude Code, also when the shell names another one. For Antigravity, set `HOME` in its `extra_env`; when that directory is inside the repository, its quota is not read.
- **Git identity:** with `forbidden_email_markers` (e.g. `["work-domain.com"]`), Overseer refuses to run, commit, or push when the Git identity matches a marker, or when Git cannot tell it.
- **Safe defaults:** `auto_push` is `false` by default. Enable it in `overseer.json` or with `--auto-push`.
- **Strict parsing:** invalid JSON, a repeated or unknown key, an unknown provider, a value of the wrong type (`"auto_push": "false"`), a file that cannot be read, or having both file names stops Overseer with an error instead of silently falling back to the defaults. `state_file`, `agent_files`, and `decisions_dir` must stay inside the repository. An `agent_files` path that does not exist gives a warning, in `overseer doctor` and at the first turn.
- **Verify command:** it runs in a shell at the repository root, without a terminal, and is stopped after `verify_timeout_seconds` (default 1800). It may use `{plan}`, the Markdown file of the repository that the goal names, and `{task}`, the task number that the goal names (`task 3`). An instruction you give while the loop runs counts before the goal. When the goal names no task ("task by task"), the agent's reply supplies `{task}`, but only if it names exactly one. Overseer prints the task and where it came from. When a value is missing, or the goal names several tasks ("tasks 2 and 3", "task 2-4"), the loop pauses instead of running a broken command.
- **Claude quota:** Overseer keeps what Claude Code says about its limits during a turn. It also reads `usage.json` inside the config directory of Claude, which something else may write (for example a statusline script that saves the `five_hour` / `seven_day` usage it receives), and takes the newer of the two for each limit. A lower number for the same window is an old one shown again, and does not count. Until one of them has something, Claude has no quota data and is chosen only when no provider with known headroom is available, or when you pin it with `/switch claude`.

### What Overseer does on your machine

Read this before the first run:

- **Agents run without permission prompts.** Overseer starts `claude` with `--permission-mode bypassPermissions` for every role that may write (including a plain prompt) and `agy` with `--dangerously-skip-permissions` for every role, reviews included. `codex` runs in the sandbox of the role (`read-only` for reviews), unless you set `OVERSEER_CODEX_SANDBOX` in your environment, which applies to every role. Run Overseer only in repositories, and on machines, where you would let an agent run commands unattended.
- **`overseer.json` is code.** Its `verify_command`, provider binaries, and `extra_env` are used when you start a turn, so read it before running Overseer in a repository you do not trust, as you would read a Makefile. A turn runs the `binary` you name there, also one inside the repository, or the CLI found in the `PATH` of its `extra_env`; when that `PATH` does not have it, the one in yours. `overseer doctor` and `overseer quotas` run no executable that lives inside the repository, unless the repository is your home directory or contains it; the usage of an `agy` that only a turn may run is not read.
- **The gate fails closed.** In the autonomous loop a commit is pushed only after the verify command (when configured) passed and the reviewer ended its reply with `OVERSEER_REVIEW: APPROVED`. A reviewer that crashes, times out, is stopped, changes the working tree, or gives no verdict line is a non-approval: the loop pauses and the commit stays local. A `git` that stops answering during the loop is a failure too. `--no-review` skips the review, not the verify command.
- **What was not approved stays pending.** A rejected commit is remembered per branch, and the next review covers it too, so it does not go up along with a later approved commit. That also holds after you amend, rebase, cherry-pick or squash it, commit its changes anew, or take only some of its files, on any branch and in any worktree of the repository: Overseer recognises it by its author and author date, and by each file it changes with the content it left there. A commit of your own that gives one of those files exactly that content is reviewed too. An approval of some of its files does not release the others. On another branch, with other content in every file or under other names, it counts as your own commit. A rejected commit is forgotten once it is approved together with a later commit that fixes it: if you then take only the first of the two to another branch, it goes up without a review. What is already on the default branch of the remote, such as a merged pull request, waits no more; your clone has to know which one that is, and `git remote set-head origin --auto` tells it. What reached another branch of the remote in another form, such as a squash, is reviewed once more when it comes to one of yours. When it was approved there only with a fix on top, in the same files, that happens on each new branch from there; a fix in other files is not noticed. A commit that you make of what an agent left uncommitted, before anybody approved that work, waits too, if you run the next loop on the same branch. With a date from before that work, which a rebase can give it, it waits only when it has a file exactly as the agent left it, or deletes one that the agent deleted. Work that you put aside, with `git stash` for example, is forgotten if a loop runs before you bring it back: from then on it counts as yours. Your commit also waits when you renamed a new file of the agent first: if one is gone, and you committed another new file or put one with its content or its name in the place of a file that was there. When Git does not answer a question about what waits, the loop pauses and nothing is pushed. The record has two copies in the Git directory (`overseer-gate.json` and `overseer-pending/`), used when `.overseer/` is deleted or put back to an old version. If the record and its first copy are there but damaged, the next review covers everything that is not on the remote yet, and Overseer warns that the reviewer may be one of the authors; when there is no remote branch to compare with, the push is refused. If all three were deleted, it is like a first run: a rejected commit cannot be told from one of yours, so it is not reviewed again and goes up with the next approved push, which lists it among the commits that no agent made.
- **Each worktree has its own Overseer, and they know what waits in the others.** What was rejected in one worktree is reviewed when it comes to another. An approval there does not settle it where it was rejected: there it waits until it is approved or pushed. When a worktree is removed, the next loop in another one takes over what was waiting. What was committed since a turn began in another worktree counts too while that turn has not ended, because it still runs or because Overseer was killed there. After a kill, run the loop there once, or remove that worktree: until then, what you commit on a branch that no other worktree had checked out when that turn began counts as the agent's. If you deleted the branch of that turn too, so does all that you committed since on any branch, because what the branch had cannot be told any more. What an agent commits in a worktree that was there before its turn counts as yours: let each worktree have its own loop. When two loops run at the same time, what the agent of one commits in a worktree that it made itself counts as the work of both if the turn of the other ends first. With two different providers and no third one, one of the two reviews it. If neither the record of another worktree nor its copy can be read, the next review covers everything that is not on the remote yet; if that happens while a loop runs, the loop pauses. An Overseer older than 0.4 does not look at what waits in the others.
- **A provider reviews its own work only when no other is left.** Every provider that wrote part of what is waiting for approval is left out of the review while another one can do it, including when the chosen reviewer hits a limit and Overseer fails over. After that, [one of the authors reviews it](#when-no-other-provider-is-left), and Overseer says so. A commit with a file exactly as one that waits left it, such as the same generated lockfile, counts the authors of that one too.
- **Automatic commits take only what the agents changed.** Uncommitted work that was already there stays as it is. A file that an agent stops tracking (`git rm --cached`) leaves the repository and stays on disk; Overseer names it when Git does not ignore it. When its content also changed, or the same commit adds that content under another name, it may have been moved, with a file put back in its place: then it stays in the repository, with what is on disk, and Overseer names it. A commit takes a file whole, so when you and an agent both changed one, whether you did it before or after its turn, the loop pauses before the commit and names it: take your edits out if they must stay yours, or run the loop again to let the files go in as they are then. An edit that you make after that pause is asked about again, and so is a file from which you took your edits out, once. The loop also asks when you committed the agent's version of a file with changes of your own and then went on editing it, because that looks the same as a commit of only a part of it. A file of yours that an agent moved is asked about too, also when the agent committed it or changed it, but not when it has both another name and other content by then. The questions file of a `decisions_dir` goes in without asking, because both sides are meant to change it; the one with your answers is never committed by Overseer. An edit that you make while an agent works, in any file, cannot be told from the agent's. The verify command and the hooks of Git may change files too, as a formatter does, and what you change while they run cannot be told from that: it all stays uncommitted. Once an agent changes one of those files again, the commit that takes the file carries it, with a warning. If an agent commits by itself, or a hook adds files, and the commit has files that you had not committed when the loop started, or that only the verify command had changed by then, the loop pauses before verify, review, and push and names them; running it again lets them go along. A new directory that is a Git repository of its own is left out, with a warning. A step that did not finish (stopped, blocked, or waiting for you) is not committed. If Overseer is killed during a turn (`kill -9`), the agent may go on working: the next run stops it, with what it started, and says so. When only processes that the agent left behind are still running, it does not touch them. It then counts everything that changed since that turn began as the agent's, your own edits and commits included, and names the files. A new branch that you start from the remote does not bring in the commits that were there before that turn.
- **Pushes go to the branch you are on**, in the remote your Git configuration names for it (`origin` when it names none). Only the approved commit is pushed, without tags and never with `--force`. The push is refused if that destination changed after the loop started. When an agent switches branches, only a branch that did not exist before, here or on the remote, gets the push; for any other, the approved commit stays local until you run the loop on that branch. Commits of your own that were not on the remote yet go along, and Overseer says how many. On a detached `HEAD`, without a remote, or when the push fails, the loop pauses with exit code 1; an approved commit whose push failed is pushed again at the start of the next loop.
- **The gate is not a security boundary.** Agents run as you, with your credentials, and can run `git push` themselves.
- **State lives in `.overseer/`** (prompts, answers, session memory, logs), readable only by you and ignored by Git. If Git tracks these files already, because an older version committed them, Overseer warns with the command that stops it. Old turn files are removed as new ones arrive. When an agent cleans the repository (`git clean`), the session memory, the questions, and your answers are put back; so is an answer that an agent erases during the turn in which you gave it, with its question when the agent deleted the file. Overseer says so, and also when the agent took out a question that you answered during the turn. In a `decisions_dir` of your own, a question whose answer the agent had to apply does not come back when it deletes the file; Overseer tells you which one and what you had answered. Only one Overseer runs in a worktree at a time; `overseer status` tells a lock in use from a stale one.
- **The panel** listens on `127.0.0.1` only, and shows and does nothing without the key in the URL that `overseer panel` prints. The browser keeps the key, and the disk only its digest. To use the panel from your phone, bring the port to a private network, such as with `tailscale serve --bg --tcp 4820 tcp://127.0.0.1:4820`, and start it with `overseer panel --also-at <name>:4820`. To install it there as an app, turn on HTTPS certificates in the admin console of Tailscale (the name of the machine then goes to a public log of certificates), serve with `tailscale serve --bg --https=4820 http://127.0.0.1:4820` instead, and use `--also-at https://<name>:4820`. Who has the key can give orders to your agents, so do not put it on the internet. What you start there runs with the environment of the panel, so set `OVERSEER_CODEX_SANDBOX` and the like for `overseer panel` too. Your messages, your choices of team, model and effort, the goal you kept, the agents you retired, the last usage that Claude Code reported, the devices with alerts, and the list of repositories are kept in `~/.local/state/overseer` (or `$XDG_STATE_HOME/overseer`), out of the repository, where an agent in a sandbox cannot write in your name. In `.overseer/` the panel itself writes only the last reading of the Antigravity quota, as `overseer status` does.
- **The email address of each account** comes from the login file of `claude` and of `codex`, and from `agy login --status`. The panel shows it, and Overseer does not keep it or send it anywhere else.
- **Alerts go through the push service of your browser** (Google's for Chrome, or that of Mozilla, Apple or Microsoft), and only after you turn them on, for each device. What goes through it is an empty message, signed with a key that Overseer makes for that: no text, no project name, and no address of yours. The service can tell that something was sent to that browser, and when. The device then asks the panel what happened, over your own network; when it cannot reach it, it says only that Overseer needs you. The panel keeps the address of the device and a digest of its secret. Alerts need the `openssl` command, which macOS and most Linux systems have.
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
