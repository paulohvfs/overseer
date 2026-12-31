<p align="center">
  <img src="docs/overseer-avatar.svg" alt="Overseer avatar" width="140" />
</p>

<h1 align="center">Overseer</h1>

<p align="center">
  <strong>Your AI coding subscriptions, working as one team.</strong><br>
  Overseer runs <strong>Claude Code</strong>, <strong>OpenAI Codex</strong>, <strong>Google Antigravity</strong>, <strong>OpenCode</strong> and <strong>Devin</strong> on your repository.<br>
  One writes, another reviews, and when one runs out of quota the next takes over.
</p>

<p align="center">
  <em>Runs on your computer · Python 3.10+, no Python dependencies · MIT</em>
</p>

<p align="center">
  <img src="docs/overseer-panel.png" alt="The overview of the panel: two questions that need an answer, two stories under way with the agent at each, what was merged today, and how much of its 5 hours and of its week each agent has used" width="100%" />
</p>

## What it does

- **Spreads the work by quota.** It reads the 5-hour and the weekly usage of each subscription, measures what a build and a review take from it, and gives each agent a part of the work as large as the room that it has.
- **Goes on when one hits its limit.** The next agent takes over in the middle of the task, with the context and the unfinished changes.
- **Has another agent review every commit.** With only one agent left, that one reviews its own work in a new session, and Overseer says so.
- **Works through your plan.** It follows a document in your repository, step after step, and piles up the decisions that need you.
- **Or builds it story by story.** You write epics, or it takes the phases of your plan as epics. An agent divides each one into stories, and they are delivered one by one: straight to your branch, or as a pull request that is merged when its checks pass. Up to three agents can build at the same time, each a story of its own. [Epics and stories](docs/stories.md)
- **Connects your tools to all of them.** Figma, Linear, or anything else that speaks MCP, from one page. [Connect a service](docs/panel.md#connect-a-service)
- **Shows what goes on,** in the terminal, in the browser and on your phone.

[How it works](docs/how-it-works.md)

## Install

You need Python 3.10 or newer, and at least one of `claude`, `codex`, `agy`, `opencode` and `devin`, logged in. OpenCode needs the plan [OpenCode Go](docs/configuration.md#opencode). Devin also reads what you wrote for other agents, [until you switch that off](docs/configuration.md#devin).

```bash
git clone https://github.com/paulohvfs/overseer && cd overseer
pipx install .
overseer doctor     # says which agents are ready
```

Developed on macOS. The whole test suite passes there with Python 3.15, and on Linux (Ubuntu 24.04) with every Python from 3.10 to 3.15. On Windows, use WSL.

## Use it

Go to your repository and open the panel or a session. Both work on the same runs.

```bash
overseer panel      # in the browser
overseer            # in the terminal
overseer continue "Work through docs/plan.md task by task"     # straight to work
```

In a new project the panel asks three things: who works there, how your tests are run, and what comes first. [The first use](docs/panel.md#the-first-use)

**In the terminal**, give it a prompt, or `/continue` with a goal. [All commands](docs/terminal.md)

<p align="center">
  <img src="docs/overseer-demo.png" alt="Overseer in the terminal: the quotas of each agent with the mark of even use, a step written by one agent, the checks, the review by another, and the push" width="760" />
</p>

**In the browser, as an app on your computer, and on your phone**, see who works on what, talk to an agent while it works, read what was done while you were away, say what you want and get stories of it, and answer the questions that need you. [The panel](docs/panel.md) · [Install it as an app](docs/panel.md#on-your-phone)

<p align="center">
  <img src="docs/overseer-app.png" alt="The panel in a window of its own on a computer, with the stories on a board: one that waits for another, two that can start, two that are being reviewed, and one that needs an answer. Above them is the field to tell Overseer what you want" width="100%" />
</p>

<p align="center">
  <img src="docs/overseer-phone.png" alt="The panel on a phone: the overview, the board of the stories, and a question with two drawings to choose from" width="100%" />
</p>

<details>
<summary>It also has a playful look, with drawn mascots that dress for the job</summary>
<p align="center">
  <img src="docs/overseer-playful.png" alt="The same page in the playful look: the drawn mascots next to what each agent has left, those at work with the hat and the tool of their role" width="100%" />
</p>
</details>

## Before the first run

- **Agents run without asking for permission.** Use Overseer only where you would let an agent run commands unattended.
- **It commits by itself, and pushes only if you turn that on.** A push waits until your checks and the review pass, unless you turn the review off.
- **`overseer.json` is code.** In a repository you do not trust, read it first.

[What Overseer does on your machine](docs/safety.md) has the details: what it commits and pushes, what it keeps, and what leaves your computer.

## Settings

It works without any. To set your checks, or to let it push, run `overseer init` and edit `overseer.json`:

```json
{ "verify_command": "pytest", "auto_push": true }
```

[Every setting](docs/configuration.md), also for another account or other quota limits · [Add another CLI agent](docs/custom-agents.md)

## Work on Overseer

```bash
pip install -e .     # in a virtualenv
python3 tools/test.py
```

The tests use fake agents only, and ignore your Git configuration and your accounts. Before you change the panel, read [how it is designed](docs/design.md).

---

Claude, Codex, Antigravity, OpenCode and Devin are names and marks of Anthropic, OpenAI, Google, the makers of OpenCode, and Cognition. Overseer is an independent project, not connected with these companies. Its characters are its own drawings, inspired by theirs.

[What changed in each version](CHANGELOG.md) · [MIT license](LICENSE)
