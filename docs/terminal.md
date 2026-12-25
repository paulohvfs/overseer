# In the terminal

```bash
# Start interactive orchestrator session
overseer

# Open the panel in the browser
overseer panel

# Run a single prompt directly
overseer "Explain how authentication works in this repo"

# Start continuous autonomous loop (commit -> verify -> cross-review)
overseer continue "Work through docs/plan.md task by task"

# Generate a starter overseer.json in your repo
overseer init

# Help for one command
overseer help continue
```

## Commands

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

## Prompts

Direct prompts get a natural answer, without task-report boilerplate. The role is `chat` unless the text clearly asks for another one (a review, a screenshot, an exploration); `/role` pins it.

A prompt is one turn: what it changed stays uncommitted, and Overseer names the files and the command that goes on from there (`/continue`, or `overseer continue` from the shell).

<details>
<summary>What a prompt may change</summary>

When the role taken from your text is a read-only one, Overseer says so as the turn starts.

A request that says not to edit anything runs with a read-only role, unless it orders an edit next to that ("don't change anything, just fix the typo"). "Don't touch the code" does so only when the rest asks for an answer, not for other work ("translate the README, don't touch the code").

When you steer a direct prompt, its access follows the steer: "ok, now fix it" lets it write, "don't change anything" stops it from writing. A role that you pinned stays.

</details>

<details>
<summary>Text that you paste</summary>

A text pasted at the prompt or while an agent works is one prompt, whatever number of lines it has. Pasted while Overseer does something else, such as reading the quotas, each line is a prompt, as if it had been typed.

</details>

## While an agent works

While a worker runs, type `/steer <msg>` (or `!<msg>`) to **redirect immediately mid-turn** (cancels the running worker, snapshots any partial work, and restarts with your new direction at highest priority), or type a normal prompt to queue it for the next step.

Live commands (`/steer`, `/pause`, `/resume`, `/stop`, `/status`, `/quotas`, `/queue`, `/switch`, `/decisions`, `/answer`, `/help`) work while an agent runs.

A line that starts with `/` is never sent to an agent, not from the shell either (`overseer /pause` is an error).

A loop started in the background (`overseer continue "..." &`) leaves the keyboard to the shell.

In the REPL, `Ctrl+C` cancels the active turn, drops the queued prompts, and returns to the prompt.

Overseer shows what each agent does while it works. It summarizes raw shell calls into short labels (`Running test suite`, `Checking git diff`, `Inspecting ...`), wraps agent thoughts cleanly, and adapts the banner and single-line spinner to both desktop and narrow mobile terminals.

## Exit codes

- `0` success
- `1` failure, pause, or another Overseer already running in the repository
- `2` wrong usage, invalid configuration, or a refused answer
- `130` for `Ctrl+C`
- `128 + signal` when a signal ends Overseer (`143` for `SIGTERM`), after it stops the agent, git, or verify command that was running, with the processes these started, except one that detached itself as a daemon. `/stop`, `/steer`, and the timeouts do the same.
