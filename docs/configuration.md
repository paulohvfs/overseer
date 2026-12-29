# Configuration

Overseer works out of the box with zero configuration. To customize verification, auto-push, quota thresholds, or isolated account directories, add an `overseer.json` (or `.overseer.json`) to your repository root (see [`examples/overseer.json`](../examples/overseer.json)):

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

## Another account for this repository

Set `providers.claude.config_dir` or `providers.codex.home_dir` to run this repository with another account directory.

They win over the provider's `extra_env`, which wins over `CLAUDE_CONFIG_DIR` / `CODEX_HOME` / `HOME` from your shell. Leave them out to use the account of the shell.

`"config_dir": "~/.claude"` is the default account of Claude Code, also when the shell names another one.

For Antigravity, OpenCode and Devin, set `HOME` in their `extra_env`; when that directory is inside the repository, their quota is not read.

## What Claude brings from your account

Your plugins of Claude Code, and the services that are connected to your Claude account, such as Gmail, go along into every project. Claude reads about all of them at the start of each session, which takes from its limits, and an agent that works alone can use them. On the page of Claude, under "Skills", you switch off what this project does not need. In a project with three plugins and four services, a session began with 26,500 tokens and not with 32,700.

It holds for the turns that Overseer starts in this project, and for nothing else. What the project asks for in its own `.claude/settings.json` stays on, and so does what you connected on the Connections page.

## OpenCode

Overseer works with the plan OpenCode Go. Install OpenCode, log in with `opencode auth login opencode`, and start Overseer again: it comes by itself. To leave it out, write `"opencode": { "enabled": false }` under `providers`.

**It only reviews at first.** Its models are many and not alike, so whether one of them builds is up to you: turn on "Writes" for it on the Agents page.

**The model.** Each role has one, with its effort, and you choose others on its page under "Roles and effort". At first it is GLM-5.3, and GLM-5.3-Flash to explore. How much a plan gives differs a lot from one model to another, and [OpenCode shows it](https://opencode.ai/console/go): in December 2026 Go gave US$ 200 a month of GLM-5.3, and US$ 15 of GLM-5.4. The list has the models of your plan that take an effort, and says "no pictures" for those that take only text. The free ones are left out, because they may be trained with what is sent to them. `OVERSEER_OPENCODE_MODEL`, such as `opencode-go/glm-5.4#high`, wins over every choice.

**Where your code goes.** To the company that runs the model that you choose, and each keeps what it gets for another time. OpenCode says how long in [its documentation](https://opencode.ai/docs/go/), and your account there may block some of them.

**What it reads.** `AGENTS.md`, as the others do. By itself OpenCode also reads the instructions and skills that you wrote for Claude Code. Overseer switches that off, since they are for another agent, and maybe for other work.

## Devin

Overseer works with the [Devin CLI](https://docs.devin.ai/cli). Install it, log in with `devin auth login`, and start Overseer again: it comes by itself, as two agents with one login. To leave out both, write `"devin": { "enabled": false }` under `providers`, and to leave out only the second one, `"devin_plan": { "enabled": false }`.

| Agent | Works with | At first |
|---|---|---|
| **Devin** | The models that are free for your account: SWE-2.1, until you choose another one | Writes |
| **Devin Plan** | The models that take from your plan: Claude Sonnet 5.6, until you choose another one | Reviews |

**Why two.** Each has room of its own. The free one goes on when the plan is used up, and what it wrote can be reviewed by the other one. You choose on the Agents page what each of them does.

**The models.** You choose one for each role, on the page of the agent under "Roles and effort". Those of the plan are marked from `$` to `$$$` by what they take of it. `OVERSEER_DEVIN_MODEL` and `OVERSEER_DEVIN_PLAN_MODEL`, such as `swe-2-1-high`, win over every choice.

**What is left.** The plan has a limit for the day and one for the week. Devin shows them only on its own screen, so Overseer opens that screen out of sight for a few seconds, types `/usage` and reads it. That takes nothing from the plan. `five_hour_limit_pct` counts for the day, and `weekly_limit_pct` for the week. At one of them Devin Plan gets no more work until that window begins again. The free models have no limit.

When the screen cannot be read, as on Windows, Devin Plan gets as much of the work as the agent with the most room. Once Devin says that the plan is used up, the others take over for two hours, and then it is tried again. If you bought more usage from Devin, or let it do so by itself, Devin Plan may take from that too.

**Why the free one does not review at first.** In December 2026 we gave Devin two pieces of work that other agents had sent back, each with three known mistakes, without saying so:

| Model | The first | The second | Took |
|---|---|---|---|
| SWE-2.1, free | approved | no answer in 25 minutes | 3 and 25 minutes |
| GLM-5.3 Flash, `$` | approved | approved | 4 and 10 minutes |
| GPT-6.2 Sol, `$$` | sent back | sent back | 1 and 2 minutes |
| Claude Sonnet 5.6, `$$` | sent back | sent back | 1 and 3 minutes |

Three stories that SWE-2.1 wrote in the same project were approved by others, one of them after a round of fixes. Two pieces of work are few: turn on "Reviews" for it if yours says otherwise.

**When it does not answer.** Now and then Devin takes a request and says nothing for a long time. When its model did nothing in the first 5 minutes of a turn, Overseer asks it again, up to twice.

**Where your code goes.** To Cognition, the company of Devin. The settings of your account there say whether it may be trained with what you send.

**What it reads.** `AGENTS.md`, as the others do. By itself Devin also reads the instructions, skills and services that you wrote for Claude Code and for other tools, and Overseer cannot switch that off for its turns. You can, in `~/.config/devin/config.json`:

```json
{ "read_config_from": { "claude": false } }
```

[Devin lists the other tools](https://docs.devin.ai/cli/reference/configuration/read-config-from) that it reads from.

## The time of a turn

An agent that works on one turn for more than an hour is stopped. `provider_timeout_seconds` (default 3600) gives it another limit.

A review may take 20 minutes, because others wait for it, and the reviewer is told when they are over. After that another agent reviews, and one that wrote in it does so in a new session when nobody else can. A story does not go back to an agent whose review of it was late while somebody else can take it. `review_timeout_seconds` (default 1200) gives it another limit.

The program of an agent may stay open after the whole answer, such as for a command that the agent left running. Overseer waits a minute for it, ends it with that command, and goes on with the answer.

What a review or a stopped turn left running in the background ends with it, such as a server that it had started to look at a page. What a writer left stays when its turn ends by itself, because the next turn may use it. A service with a session of its own, such as a database, always stays.

## Checks

The panel can find the `verify_command`, try it and write it here, in [the first use](panel.md#the-first-use) of a project. It runs in a shell at the repository root, without a terminal, and is stopped after `verify_timeout_seconds` (default 1800). For stories that go as pull requests it can run [in a copy of the project](stories.md#how-they-are-delivered), so that no agent waits for it.

It may use `{plan}`, the Markdown file of the repository that the goal names, and `{task}`, the task number that the goal names (`task 3`). An instruction you give while the loop runs counts before the goal.

When the goal names no task ("task by task"), the agent's reply supplies `{task}`, but only if it names exactly one. Overseer prints the task and where it came from.

When a value is missing, or the goal names several tasks ("tasks 2 and 3", "task 2-4"), the loop pauses instead of running a broken command.

## Commits and pushes

**Safe defaults.** `auto_push` is `false` by default. Enable it in `overseer.json` or with `--auto-push`.

**Git identity.** With `forbidden_email_markers` (e.g. `["work-domain.com"]`), Overseer refuses to run, commit, or push when the Git identity matches a marker, or when Git cannot tell it.

**Keys and passwords.** Overseer commits and pushes nothing that has [what looks like a key](safety.md#what-it-pushes). `secrets_allowed_in` names where one may be: files, folders, and patterns, such as `["tests/keys", "app/google-services.json", "*.pem"]`. `["*"]` turns the search off. It counts from the next run on.

## Mistakes in the file

Invalid JSON, a repeated or unknown key, an unknown provider, a value of the wrong type (`"auto_push": "false"`), a file that cannot be read, or having both file names stops Overseer with an error instead of silently falling back to the defaults.

`state_file`, `agent_files`, and `decisions_dir` must stay inside the repository. An `agent_files` path that does not exist gives a warning, in `overseer doctor` and at the first turn.

An agent gets the whole file of its role before what Overseer asks. Where the two differ on who commits and pushes, on which files the turn may write, or on how the answer ends, Overseer counts, and the agent is told so. So a file that you also use without Overseer can stay as it is.

## The quota of Claude

Overseer keeps what Claude Code says about its limits during a turn. It also reads `usage.json` inside the config directory of Claude, which something else may write (for example a statusline script that saves the `five_hour` / `seven_day` usage it receives), and takes the newer of the two for each limit.

A lower number for the same window is an old one shown again, and does not count.

Until one of them has something, Claude has no quota data and is chosen only when no provider with known headroom is available, or when you pin it with `/switch claude`.
