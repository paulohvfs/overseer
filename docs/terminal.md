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

# Divide the next epic into stories, and build them one at a time
overseer continue --stories

# Generate a starter overseer.json in your repo
overseer init

# What was done while you were away, and what each agent has left
overseer recap
overseer quotas

# Help for one command
overseer help continue
```

## What the screen tells

A session opens with a line for what was done since you last typed something, if that was more than 10 minutes ago, and with the decisions that wait for you. Below are the agents, with two bars each: the 5 hours and the week.

- The colored part is what was used, and `╷` is the limit where Overseer stops giving it turns.
- `┃` is where even use would be by now. It is green while the agent has quota in reserve, and red when it is in deficit.
- The end of the line tells what comes next: when the quota begins again, or when the agent reaches its limit at this pace.

While an agent works, the last line tells where the step is (`Write ─ Check ─ Review ─ Push`, and `CI ─ Merge` for a pull request), what the agent does, and for how long. What you type is on the line below it. When a run ends, Overseer sums it up: the steps, the commits, whether all of them are approved and pushed, and who did what.

The signs in front of the lines: `✓` done, `!` needs your attention, `↩` sent back by the review, `↑` pushed, `◷` waiting, `↻` a free reset of the quota. The bar `┃` at the side of an answer has the color of the agent.

Below 90 columns everything takes less room, down to the width of a phone. With `NO_COLOR` set, or when the output goes to a file, there are no colors, and the text tells the same.

## Commands

| Command | Description |
|---|---|
| `/continue [goal]` | Start continuous autonomous loop with verification and cross-review |
| `/stories [command]` | Show [the stories and epics](stories.md), add one, or have them built. `/stories help` lists the commands |
| `/recap [all]` | Tell what was done since you were last here, in the words of the agents. `all` adds the turns that led to no commit |
| `/quotas` | Show what each agent has left and until when, who builds and who reviews next, and what a turn usually takes |
| `/connections [command]` | Show what the agents reach through MCP. `add <address or command>` connects a service to all of them, and `codex add <address>` only to one. `login <name>`, `allow <name>` and `remove <name>` do the rest |
| `/reset [codex]` | Show the free resets of the quota, or use the one that expires first |
| `/roles` / `/role [name\|auto]` | List or pin specialist profiles (`chat`, `implement`, `implement_strong`, `review`, `re_review`, `final_review`, `visual`, `explore`, `investigate`) |
| `/switch [<provider>\|auto]` | Pin a preferred provider (`claude`, `codex`, `antigravity`, `opencode`, `devin`, `devin_plan`, or a registered one) or return to automatic balancing. Pinning a provider whose login failed also tries it again at once |
| `/decisions` / `/answer <id> <option> [note]` | View or answer pending human decisions in `.overseer/decisions.json`. An option of several words needs no quotes |
| `/steer <msg>` / `!<msg>` | Redirect the active worker immediately mid-turn (cancels current run, preserves partial work, pivots right away) |
| `/pause` / `/resume` / `/stop` | Pause after the current step, cancel the pause, or stop the active turn and the loop now |
| `/always [on\|off]` | While the loop runs: keep it going, as `overseer continue --always` does, or let it end with this round. During a wait, `/resume` tries again at once |
| `/queue [edit <n> <text> \| remove <n> \| clear]` | Show the prompts waiting for the next step, change or remove one, or remove all |
| `/status` / `/clear` / `/new` / `/help` / `/exit` | Tell what runs and what waits, clear the screen and show the agents, forget the conversation, list the commands, or exit |

From the shell, the same are `overseer stories`, `overseer recap [all]`, `overseer quotas`, `overseer reset [codex]`, `overseer connections`, `overseer decisions` and `overseer status`. Only there, `overseer variables hide` [keeps variables of your terminal from the agents](safety.md#what-agents-get-from-your-terminal). For scripts, `stories`, `quotas`, `decisions` and `status` take `--json`.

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

While a worker runs, type `/steer <msg>` (or `!<msg>`) to **redirect immediately mid-turn** (cancels the running worker, snapshots any partial work, and restarts with your new direction at highest priority), or type a normal prompt. Claude and Codex read it while they work, as soon as the command that they are in ends, and answer it. With another agent, or when it is for one that does not work now, it waits for the next step.

Live commands (`/steer`, `/pause`, `/resume`, `/stop`, `/status`, `/quotas`, `/queue`, `/switch`, `/decisions`, `/answer`, `/stories`, `/help`) work while an agent runs.

A line that starts with `/` is never sent to an agent, not from the shell either (`overseer /pause` is an error).

A loop started in the background (`overseer continue "..." &`) leaves the keyboard to the shell.

In the REPL, `Ctrl+C` cancels the active turn, drops the queued prompts, and returns to the prompt.

Overseer shows what each agent does while it works: a line for each command in plain words (`Running test suite`, `Reading plan.md`), and what the agent says on the way.

## Exit codes

- `0` success
- `1` failure, pause, or another Overseer already running in the repository
- `2` wrong usage, invalid configuration, or a refused answer
- `130` for `Ctrl+C`
- `128 + signal` when a signal ends Overseer (`143` for `SIGTERM`), after it stops the agent, git, or verify command that was running, with the processes these started, except one that detached itself as a daemon. `/stop`, `/steer`, and the timeouts do the same.
