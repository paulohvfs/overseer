# The panel

```bash
overseer panel            # opens this repository, or the list of projects from any other folder
overseer panel ~/a ~/b    # adds these two to the list
```

It opens in the browser and follows the Overseer that runs in each repository. Closing it stops nothing. The browser remembers its key, so after the first time `http://127.0.0.1:4820/` is enough while the panel is open.

![The panel on a phone: the overview, the board of the stories, and a question with two drawings to choose from](overseer-phone.png)

[The pages](#the-pages) · [Start a run](#start-a-run) · [See what happens](#see-what-happens) · [Decide](#decide) · [Steer](#steer) · [Connect a service](#connect-a-service) · [Accounts and quotas](#accounts-and-quotas) · [Look](#look) · [On your phone](#on-your-phone) · [Alerts](#alerts) · [Updates](#updates)

## The pages

| | |
| --- | --- |
| **Overview** | What needs you, what is under way, what was merged today, and how much of its 5 hours and of its week each agent has used |
| **Plan** | [Epics and stories](stories.md), on a board, and the conversation in which you [tell Overseer what you want](stories.md#tell-overseer-what-you-want) |
| **Agents** | Who writes and who reviews, and the limits of each. The page of an agent has its conversation, commands, model and effort |
| **Connections** | What the agents reach besides the project |
| **Settings** | What you choose once: how stories are delivered, where the checks run, the guide, links, the look, alerts |

They are on the left on a computer, and at the bottom on a phone. What you change while a run goes on is in its "Run settings".

## The first use

In a project where Overseer never ran, the overview asks three things. You can leave them at any time and come back.

1. **Who works here.** Which of the four agents are installed and logged in on this computer, and what the others need. One is enough.
2. **How do you see that it works.** The command that runs your tests. Overseer finds it in files such as `package.json`, `pyproject.toml`, `Makefile` or `Cargo.toml`, and you can change it. It runs only when you press "Try it". "Use it" puts it into your [`overseer.json`](configuration.md) as `verify_command`, for you to commit. Without tests yet, only the review decides whether something is done.
3. **What comes first.** A few words are enough. They become [a story](stories.md), which one agent builds and another one reviews. With a [guide](how-it-works.md#the-guide-of-a-project) in the project you can leave it empty.

When that story is done, the overview shows who did what, what changed, and what you can do next.

## Start a run

**Projects.** Choose one on the left, or under its name at the top on a phone. "Add a project" has every repository where Overseer ran, one where it runs now, and the other repositories next to those or in folders such as `~/Projects`. Several can work at the same time, and one panel follows them all.

**Start.** When nothing runs, the overview has a card for it. It names [the guide of the project](how-it-works.md#the-guide-of-a-project), so that you can press Start without writing anything. Write a goal when you want something else this time, and keep it for every run if you like.

The loop runs as with `overseer continue`, and goes on when you close the panel.

**Step by step or story by story.** Step by step, the agents follow the guide. Story by story, they build your epics one at a time: each is divided into stories, and those are delivered one by one, on the branch or as pull requests. The Plan page shows how far everything is, and there you say what else you want: [Epics and stories](stories.md).

A project without a guide has a button that asks an agent to write one, for you to read before anything runs with it.

**Run nonstop.** A switch above Start, and in the run settings while the loop runs. When nobody has quota, or nobody can review what was built, Overseer waits and picks up again on its own.

A decision that waits for you does not stop it: the agent leaves it open and takes other work that does not depend on it, also when the plan puts that work later, so the decisions pile up until you look.

When everything left needs you, after two rounds in a row without a commit it rests for 30 minutes, or until you answer a pending decision or leave a message. While you say nothing to agents that wait for you, the next rest is 1 hour, and then each is 2 hours. It ends when a round finds nothing left to do, or when you stop it. In a terminal it is `overseer continue --always`.

A Mac stays awake while the loop runs, with the screen off if you like; on Linux, set the computer not to sleep.

## See what happens

**Overview.** "Needs you" is always first: the questions, what waits for your approval or your merge, what could not be finished, and a login that ran out. Each row says why, and has what you can do about it. After an answer the next question opens in the same window. "Under way" has a row for each story, with who works on it, in which role, and how far it is. "Pause" ends the run after this step, and "Stop now" is in the run settings.

**Activity.** All that happened, the last thing first: the turns with their verdicts, the commits, what the run said, your messages, and the new images and sounds. It opens from what was merged today, on the overview.

While the project's checks run no agent works: the page says so, with the time that they took before, so that it does not look like something waits for you. To have the agents go on meanwhile, let [the checks run in a copy](stories.md#how-they-are-delivered). The review and the checks of a story are then at work at the same time. More than one agent can also [build at the same time](stories.md#how-they-are-delivered), each a story of its own, and the overview has a row for each. The checks can also go to another computer of yours: "Checks on" in the run settings moves them there and back.

**One page per agent.** What it is doing in plain words, each command with its time and result, the assets it made (with the version from before), its answer, and the skills and instructions that it reads. The summary comes from the log of the turn: no model is asked, so it uses no quota.

**Links.** The overview has the repository on GitHub, GitLab or wherever `origin` is, and what you add under "Pages and links" on the Settings page. That takes a web address, such as the project's file in Figma or its board, which goes by the name of the service or one that you give it. Overseer only keeps the address: it does not open it, and the agents do not get it. For that, see [Connect a service](#connect-a-service).

**Pages of the project.** A gallery that the agents build, a coverage report, the docs: in the same place you add any `.html` file of the project to those links, for all your devices. It opens in a new tab, always as the file is at that moment, and its address stays the same, so you can keep it as a bookmark. The page may load what is in its folder and below. It cannot load anything from the internet, keep data in the browser, or send forms. A page goes by its own title, and you can give it another name for the panel. The list is yours alone: it is not in the repository.

**What changed.** A commit on the Activity page opens with what it did to every file and, for an image, the one from before next to the new one.

**While you were away.** When you come back after 20 minutes or more, a card tells what was done since your last look, in the words of the agents, and stays until you close it.

## Decide

A decision that is about an image, a video or a sound shows it, with its versions side by side. Enlarge one and go from version to version in the same place, listen to each sound, choose a version of each piece, and answer. Until an agent has read an answer you can take it back.

An agent may write a question in the middle of its work and go on with what the question is about, such as a drawing. So the page shows it once that turn has ended, when it no longer changes.

A clip has a picture from inside it, its length, and a mark when it was made without sound. It begins to play before all of it is loaded. Next to it are the clips of the other answers, and the button that chooses this one.

A phone plays H.264 only with `yuv420p`, and a heavy clip not everywhere. There the panel shows a light copy instead, no wider than 1280 pixels, when `ffmpeg` is on the computer that runs it. It takes a few seconds the first time. The copies are in `~/.local/state/overseer/clips`, the last 24 of them.

<details>
<summary>How an agent writes a decision with pictures, clips or sounds</summary>

An agent leaves a decision for you in `.overseer/decisions.json`. To show what it is about, it adds `media`: the path of a file in the repository, a list of versions, or several pieces with their versions. An option may have `media` of its own. Images, `.mp4`, `.webm` and `.mov` clips, and `.mp3`, `.ogg` and `.wav` sounds are shown. Images and sounds may have up to 40 MB each.

Agents are told to show you what moves in a clip of all of it at normal speed, next to the clip that it follows when there is one, and to keep pictures for what stands still.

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

An option with `"nothing_to_do": true` leaves nothing to do, such as "It stays as it is". When you choose it and write nothing besides, the question ends there. [When one needs you](stories.md#when-one-needs-you)

The agents are told how to write one, so you do not have to ask for it.

</details>

## Steer

**The conversation.** The page of an agent opens on what it says and does, as it happens, after its last turns in short. Write in the field below it. Claude and Codex read a message while they work, as soon as the command that they are in ends. They answer it there and go on, without losing what they did. The others cannot, so their messages wait for the next step.

"Interrupt now" is for when you do not want to wait for that: the agent stops, keeps the changes that it made, and begins again with your message. When an agent does not work, choose the role that it should take, and the message goes to the next step. When nothing runs, it starts one turn, which commits nothing.

With several agents at the same time, your message is for the story that the agent works on when you send it. The agents of the other stories do not get it.

A reviewer reads your message too, but it changes no files. When you ask it for a change, it says so, and the next step gets the message.

With `OVERSEER_LIVE_MESSAGES=off` where Overseer runs, every message waits for the next step.

Each message says where it is, in the conversation and under "Your messages" on the Activity page: it waits for the next step, an agent has it, or it has an answer. Until an agent has it you can edit it or take it back. The agent answers in a few sentences, and "See all it did" opens the turn. When the agent that you chose cannot work, another one gets it, and the message says which. Messages that wait stay for the next run when this one ends. When you stop a run, they are kept as not answered, and "Send again" puts one back.

**Who does what.** The Agents page says which agents write and which review, in this repository. Leave one out, let one only review, or work with a single agent. Cross-review is at the top of it, and turns on and off also while the loop runs. "Writes again at" a time under an agent means that a story would not fit in what it has left: it only reviews until then, unless nobody else can write. Your switches stay as you left them. See [which agent gets the turn](how-it-works.md#which-agent-gets-the-turn).

With review off, a commit goes on when the verify command passes, and at once when there is none. An agent that is left out still answers when you write to it.

**Model and effort,** per agent and role. A change applies from the next turn of that agent.

`OVERSEER_CLAUDE_MODEL`, `OVERSEER_CLAUDE_EFFORT`, `OVERSEER_CODEX_EFFORT`, `OVERSEER_AGY_MODEL`, `OVERSEER_OPENCODE_MODEL`, `OVERSEER_DEVIN_MODEL` and `OVERSEER_DEVIN_PLAN_MODEL`, when set where Overseer runs, win over what you choose here. `--no-review` wins over the Agents page, for that run.

## Connect a service

"Connections" has what the agents reach besides the project through [MCP](https://modelcontextprotocol.io), such as Figma, Linear, Notion or a tool of yours. Each agent has its own list in its own CLI, so the page shows, for each service, how it is for each of them.

**Connect.** Choose a service that is known, or give the address of another one, or the command that starts it, and which agents get it. If it wants a key, open "It needs a key, not a login" and write it as the service tells you: Overseer gives it to the CLI and keeps nothing.

**Log in.** Each agent logs in by itself, as the account that you choose on the page of the service. On another device, such as a phone, the last page of the login does not open, because it is on the computer of Overseer: copy its address and paste it into the page. Antigravity logs in only on its own screen: open `agy` in the project, type `/mcp`, choose the service, and then Authenticate. OpenCode logs in with `opencode mcp auth <name>`, in the project, and Devin with `devin mcp login <name>`.

**Whom it counts for.** With Claude a service is for you in this project only. The others keep one list for each account, so what you connect there is in every project that uses that account. [An account for this project](configuration.md#another-account-for-this-repository) keeps them apart.

**Without asking.** What you connect here is used without a question to you, because in the middle of a run nobody is there to answer. A service that you gave to Codex yourself may say "Asks before each use", and then a run cannot use it until you press "Allow". Think of what the service lets an agent do before you connect it: [What Overseer does on your machine](safety.md#agents-run-without-permission-prompts).

**From a plugin or an account.** What an agent has from there is at the end of the page, and "Connect" gives it to the others. Overseer does not take it out: turn the plugin off in the CLI of that agent.

What you change counts from the next turn of that agent. Some services limit how often a free account may read from them, and agents that work all night reach such a limit soon.

## Accounts and quotas

**Whose account.** Each agent shows the email address of the account that it uses in this repository, when it is logged in with one. An agent that works with an API key shows none.

**When a login runs out.** The agent shows as logged out, with the command that logs in to the account it uses here. Type it on the computer where the agents run, then press "I logged in". Until then the others go on without it, and it is tried again from time to time. Overseer never sees a password.

**Whether a quota lasts.** The colored mark on each bar is where the use would be by now if it were spent evenly, to reach the limit at the reset. Before it, the mark is green and the agent has quota in reserve. After it, the mark is red and it is in deficit. A window that has just begun has no mark yet. The line below tells how much, and when the agent reaches its limit if it goes on as lately.

Lately is the last hour for the 5h window and the last day for the week, or the whole window while there are no readings from that far back. It is an estimate: a heavier step brings it closer. The limit is where Overseer stops giving work to that agent, the thin line on the bar.

**A free reset.** Providers give one now and then: it fills the quota again when you want, at a limit or near it, and most expire.

- **Codex:** the panel shows how many you have, and its page when each expires. "Use it now" uses the one that expires first. If you forget it, Overseer tries it in its last half hour, and tells you on the page and in an alert when it was used. A switch next to it turns that off. The panel or a run has to be open then, on a computer that is awake.
- **Claude and Antigravity:** no program can use theirs. Type `/limit-reset` in Claude Code or open the usage settings of claude.ai, and look at `/usage` in `agy`. Overseer notices the new quota within 5 minutes.

**An agent whose plan you cancelled.** Press "Retire" and it gets no turns, reviews, messages or settings, in every repository that uses the same account. The others share its work, down to one that does everything. With nobody left, the loop pauses. "Bring back" undoes it. In the playful look the agent is a ghost behind its gravestone, and the button says "Insert coin".

When Claude Code or Codex itself says that the plan ended, Overseer does the same, and tries that agent again after 6 hours, or at once with `/switch <agent>`.

## Look

"Look" on the Settings page changes how the page looks, for this browser only. What it says and does is the same in both looks, and each follows the dark or light setting of your system.

**Pro,** the one it starts with. Each agent is lit while it can work, and one mark in its corner tells the rest:

| Mark | Meaning |
| --- | --- |
| The sign of a role | It works, in that role |
| No mark | Ready |
| Clock | Out of quota, until the reset |
| Key | Its login ran out, and it needs you |
| Warning sign | It cannot be used now, and the page says why |
| Minus | Left out of the team |
| No mark, and no color | Retired |

**Playful.** Drawn mascots that wear the hat and hold the tool of their role.

## On your phone

To use the panel from your phone, bring the port to a private network, such as with `tailscale serve --bg --tcp 4820 tcp://127.0.0.1:4820`, and start it with `overseer panel --also-at <name>:4820`.

To install it there as an app, turn on HTTPS certificates in the admin console of Tailscale (the name of the machine then goes to a public log of certificates), serve with `tailscale serve --bg --https=4820 http://127.0.0.1:4820` instead, and use `--also-at https://<name>:4820`.

Who has the key can give orders to your agents, so do not put it on the internet.

What you start there runs with the environment of the panel, so set `OVERSEER_CODEX_SANDBOX` and the like for `overseer panel` too.

**As an app.** Chrome and Edge can install the panel, from the Settings page or from their own menu. It gets its icon and its own window, on a computer and on Android. A phone asks for the `https` address above.

The app shows what `overseer panel` serves, so that has to be running. When nobody answers for a few seconds, the app says so, and it goes on by itself once somebody does.

## Alerts

The bell turns them on, for each device, and the first one comes at once to show that they work. The browser may take a minute to answer.

**Send a test** in the same window says whether this device got it. If it did not, **Set up again** gives the device a new address. If the test arrived and you saw nothing, the device hides it: allow notifications for the app and the browser in its settings.

You get a notification on your phone or computer when a decision, a story or a proposal of Overseer waits for you, when an agent answers a message or a comment of yours, when Overseer answers what you said, when one of a run needs you to log in, when a run ends without you, when Overseer used a free reset that was about to expire, and when a run looks stuck: 10 minutes without a sign of the agent, one command for 30 minutes, nothing at all for 30 minutes after a turn, or a third rejection in a row.

Each question comes once. While you use the panel, on any device, nothing is sent: what needs you is on the page already. A phone that was asleep hears how things are when it wakes up, and not what you have answered since.

What you deal with on one device goes from the others. The old notification leaves without a sound, and when something else still waits, one with what is left takes its place.

The same window shows how long the last notification took to reach this device. If that is minutes, the phone is saving battery: let the browser or the app run without restrictions in its battery settings.

They come with the page closed, while `overseer panel` runs and the computer is awake. On a phone they need the `https` address.

What goes through the push service, and what does not: [what leaves your computer](safety.md#what-leaves-your-computer).

## Updates

A newer version shows up in the corner of the page, on the computer and on the phone. **What's new** says what changed, and **Update** takes it: the panel starts again by itself, and the page comes back with what you typed. The cross puts it off for half a day.

It shows up when there is a new release on GitHub, and when the files of Overseer changed since the panel was started, such as after a `git pull`.

| How you installed it | What Update does |
| --- | --- |
| `pipx install .` | `git pull --ff-only` in the checkout, and `pipx upgrade` |
| `pip install -e .` or `pipx install -e .` | `git pull --ff-only` in the checkout |
| Another way | The page shows what to run. After that, Update starts the panel again |

It changes nothing when the checkout has changes that are not committed, and the panel stays as it is when the new version does not start.

**A run that goes on nonstop comes along.** Nobody has to press Start again:

- With several agents at the same time, no agent is interrupted. The checks that run now end first, and then the new version takes over. Each agent goes on with its turn, and has the new version from the next one on.
- Otherwise the run finishes its step, ends, and starts again with the new version. So does every run on Windows.

Pause or Stop ends the run as always, also while it waits for the new version. Runs with a number of steps, and those in a terminal, end with the version they began with.

Overseer asks GitHub for the last release at most every 6 hours, and only while the panel runs. `OVERSEER_NO_UPDATE_CHECK=1` turns that off.

## Older versions

An Overseer older than 0.7 that is still running can be watched, but it does not hear the panel until you start it again.
