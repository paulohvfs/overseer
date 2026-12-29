# What Overseer does on your machine

Read the first five parts before your first run. The rare cases are folded.

## Agents run without permission prompts

Overseer starts `claude` with `--permission-mode bypassPermissions` for every role that may write (including a plain prompt), and `agy` with `--dangerously-skip-permissions` `opencode` with `--auto` and `devin` in its mode `bypass` for every role, reviews included. A review of OpenCode runs as its agent `plan`, and one of Devin as its agent `review`. Both can run commands and have no tools to write files.

`codex` runs in the sandbox of the role (`read-only` for reviews), unless you set `OVERSEER_CODEX_SANDBOX` in your environment, which applies to every role.

A service that you [connect](panel.md#connect-a-service) to them is used without a question too, with all that your login there may do.

Run Overseer only in repositories, and on machines, where you would let an agent run commands unattended.

## `overseer.json` is code

Its `verify_command`, provider binaries, and `extra_env` are used when you start a turn, so read it before running Overseer in a repository you do not trust, as you would read a Makefile. The panel can look for the command of your tests in a new project, and runs it only when you press "Try it".

A turn runs the `binary` you name there, also one inside the repository, or the CLI found in the `PATH` of its `extra_env`; when that `PATH` does not have it, the one in yours. `overseer doctor` and `overseer quotas` run no executable that lives inside the repository, unless the repository is your home directory or contains it; the usage of an `agy` that only a turn may run is not read.

## What agents get from your terminal

Agents, checks and hooks get the variables of the terminal that you start Overseer in, as when you start them there yourself. The panel passes them on to every project, for as long as it is open. When that terminal also has the keys of other work, hide those:

```bash
overseer variables hide 'WORK_*' OTHER_TOKEN
```

`*` stands for any letters. `overseer variables` tells what is hidden, and which of it this terminal has. `overseer variables unhide 'WORK_*'` takes it back.

What you hide counts for every project: for an agent from its next turn on, and for what else Overseer starts, such as the checks and `gh`, from its own next start on. An agent gets one of them all the same where the `extra_env` of a project names it.

This is no lock. An agent runs as you, and can read the files that such keys come from. What a file sets for every shell, as `~/.zshenv` does, also comes back in the commands of an agent: keep keys in the file for terminals, such as `~/.zshrc`.

What belongs to a Claude Code session that you start Overseer in stays there.

## What it commits

Automatic commits take only what the agents changed. Uncommitted work that was already there stays as it is.

A commit takes a file whole, so when you and an agent both changed one, whether you did it before or after its turn, the loop pauses before the commit and names it: take your edits out if they must stay yours, or run the loop again to let the files go in as they are then.

A step that did not finish (stopped, blocked, or waiting for you) is not committed.

<details>
<summary>Files that you and an agent both changed, or that moved</summary>

A file that an agent stops tracking (`git rm --cached`) leaves the repository and stays on disk; Overseer names it when Git does not ignore it. When its content also changed, or the same commit adds that content under another name, it may have been moved, with a file put back in its place: then it stays in the repository, with what is on disk, and Overseer names it.

An edit that you make after the pause is asked about again, and so is a file from which you took your edits out, once. The loop also asks when you committed the agent's version of a file with changes of your own and then went on editing it, because that looks the same as a commit of only a part of it. A file of yours that an agent moved is asked about too, also when the agent committed it or changed it, but not when it has both another name and other content by then.

The questions file of a `decisions_dir` goes in without asking, because both sides are meant to change it; the one with your answers is never committed by Overseer.

</details>

<details>
<summary>What you, a hook or the checks change while an agent works</summary>

An edit that you make while an agent works, in any file, cannot be told from the agent's. The verify command and the hooks of Git may change files too, as a formatter does, and what you change while they run cannot be told from that: it all stays uncommitted. Once an agent changes one of those files again, the commit that takes the file carries it, with a warning.

If an agent commits by itself, or a hook adds files, and the commit has files that you had not committed when the loop started, or that only the verify command had changed by then, the loop pauses before verify, review, and push and names them; running it again lets them go along.

A new directory that is a Git repository of its own is left out, with a warning.

</details>

<details>
<summary>When Overseer is killed during a turn</summary>

If Overseer is killed during a turn (`kill -9`), the agent may go on working: the next run stops it, with what it started, and says so. When only processes that the agent left behind are still running, it does not touch them. It then counts everything that changed since that turn began as the agent's, your own edits and commits included, and names the files. A new branch that you start from the remote does not bring in the commits that were there before that turn.

</details>

## What it pushes

**The gate fails closed.** In the autonomous loop a commit is pushed only after the verify command (when configured) passed and the reviewer ended its reply with `OVERSEER_REVIEW: APPROVED`.

A reviewer that is stopped, changes the working tree, or gives no verdict line is a non-approval: the loop pauses and the commit stays local. When its program crashes or times out, another agent reviews that did not write any of it. If there is none, that is a non-approval too. A `git` that stops answering during the loop is a failure too.

`--no-review` skips the review, not the verify command.

**Pushes go to the branch you are on**, in the remote your Git configuration names for it (`origin` when it names none). Only the approved commit is pushed, without tags and never with `--force`. The push is refused if that destination changed after the loop started.

Commits of your own that were not on the remote yet go along, and Overseer says how many.

On a detached `HEAD`, without a remote, or when the push fails, the loop pauses with exit code 1; an approved commit whose push failed is pushed again at the start of the next loop.

When an agent switches branches, only a branch that did not exist before, here or on the remote, gets the push; for any other, the approved commit stays local until you run the loop on that branch.

**Keys and passwords stay here.** Before Overseer commits what an agent did, it looks through the new lines for what looks like a key: a private key, or one of AWS, GitHub, GitLab, Google, Slack, Stripe, npm, PyPI, Hugging Face, SendGrid, OpenAI or Anthropic. If there is one, nothing is committed, and an agent takes it out. After two tries it waits for you.

Before a push it looks through every commit that would go up, also yours and those that an agent made by itself. It refuses the push when one of them has a key, also when a later commit took it out, because a push publishes them all. A story waits for you then, and the others go on.

You get the file and the line, never the value. A password that somebody made up has no such form, so only the reviewer looks for those. Files that are not text are not looked through, and neither are messages of commits.

When what it found is no secret, such as the key of a web app that everybody may see, [name the file](configuration.md#commits-and-pushes).

**The gate is not a security boundary.** Agents run as you, with your credentials, and can run `git push` themselves.

**Pull requests** are only for runs that go [story by story](stories.md#how-they-are-delivered), and only if you choose them. Overseer then pushes to branches of its own (`overseer/…`), and opens the pull request with your GitHub CLI, in your name. It merges only if you choose that too: exactly the commit that was approved, after CI passed, and never around the rules of the repository. A branch that was merged is deleted, here and on GitHub.

## Who reviews

A provider reviews its own work only when no other is left. Every provider that wrote part of what is waiting for approval is left out of the review while another one can do it, including when the chosen reviewer hits a limit and Overseer fails over. After that, [one of the authors reviews it](how-it-works.md#when-no-other-provider-is-left), and Overseer says so.

A commit with a file exactly as one that waits left it, such as the same generated lockfile, counts the authors of that one too.

## What was not approved stays pending

A rejected commit is remembered per branch, and the next review covers it too, so it does not go up along with a later approved commit.

A rejected commit is forgotten once it is approved together with a later commit that fixes it: if you then take only the first of the two to another branch, it goes up without a review.

<details>
<summary>Commits that you rewrite, split, move or rename</summary>

A rejected commit stays pending after you amend, rebase, cherry-pick or squash it, commit its changes anew, or take only some of its files, on any branch and in any worktree of the repository: Overseer recognises it by its author and author date, and by each file it changes with the content it left there. A commit of your own that gives one of those files exactly that content is reviewed too. An approval of some of its files does not release the others. On another branch, with other content in every file or under other names, it counts as your own commit.

A commit that you make of what an agent left uncommitted, before anybody approved that work, waits too, if you run the next loop on the same branch. With a date from before that work, which a rebase can give it, it waits only when it has a file exactly as the agent left it, or deletes one that the agent deleted.

Work that you put aside, with `git stash` for example, is forgotten if a loop runs before you bring it back: from then on it counts as yours.

Your commit also waits when you renamed a new file of the agent first: if one is gone, and you committed another new file or put one with its content or its name in the place of a file that was there.

</details>

<details>
<summary>What other branches of the remote have</summary>

What is already on the default branch of the remote, such as a merged pull request, waits no more; your clone has to know which one that is, and `git remote set-head origin --auto` tells it.

What reached another branch of the remote in another form, such as a squash, is reviewed once more when it comes to one of yours. When it was approved there only with a fix on top, in the same files, that happens on each new branch from there; a fix in other files is not noticed.

</details>

<details>
<summary>Where the record is, and what happens when it is damaged</summary>

When Git does not answer a question about what waits, the loop pauses and nothing is pushed.

The record has two copies in the Git directory (`overseer-gate.json` and `overseer-pending/`), used when `.overseer/` is deleted or put back to an old version. If the record and its first copy are there but damaged, the next review covers everything that is not on the remote yet, and Overseer warns that the reviewer may be one of the authors; when there is no remote branch to compare with, the push is refused.

If all three were deleted, it is like a first run: a rejected commit cannot be told from one of yours, so it is not reviewed again and goes up with the next approved push, which lists it among the commits that no agent made.

</details>

## Several worktrees

Each worktree has its own Overseer, and they know what waits in the others. What was rejected in one worktree is reviewed when it comes to another. An approval there does not settle it where it was rejected: there it waits until it is approved or pushed.

When a worktree is removed, the next loop in another one takes over what was waiting.

<details>
<summary>Turns and loops that overlap</summary>

What was committed since a turn began in another worktree counts too while that turn has not ended, because it still runs or because Overseer was killed there. After a kill, run the loop there once, or remove that worktree: until then, what you commit on a branch that no other worktree had checked out when that turn began counts as the agent's. If you deleted the branch of that turn too, so does all that you committed since on any branch, because what the branch had cannot be told any more.

What an agent commits in a worktree that was there before its turn counts as yours: let each worktree have its own loop.

When two loops run at the same time, what the agent of one commits in a worktree that it made itself counts as the work of both if the turn of the other ends first. With two different providers and no third one, one of the two reviews it.

If neither the record of another worktree nor its copy can be read, the next review covers everything that is not on the remote yet; if that happens while a loop runs, the loop pauses. An Overseer older than 0.4 does not look at what waits in the others.

</details>

## What it keeps, and where

**State lives in `.overseer/`** (prompts, answers, session memory, logs), readable only by you and ignored by Git. If Git tracks these files already, because an older version committed them, Overseer warns with the command that stops it. Old turn files are removed as new ones arrive.

Only one Overseer runs in a worktree at a time; `overseer status` tells a lock in use from a stale one.

<details>
<summary>When an agent deletes questions or answers</summary>

When an agent cleans the repository (`git clean`), the session memory, the questions, and your answers are put back; so is an answer that an agent erases during the turn in which you gave it, with its question when the agent deleted the file. Overseer says so, and also when the agent took out a question that you answered during the turn. In a `decisions_dir` of your own, a question whose answer the agent had to apply does not come back when it deletes the file; Overseer tells you which one and what you had answered.

</details>

Your messages, your choices of team, model and effort, the goal you kept, [the stories](stories.md), the agents you retired, the last usage and the free resets that Claude Code and Codex reported, what the last turns of each agent took from its quota, the devices with alerts, and the list of repositories are kept in `~/.local/state/overseer` (or `$XDG_STATE_HOME/overseer`), out of the repository, where an agent in a sandbox cannot write in your name.

In `.overseer/` the panel itself writes only the last readings of the quotas of Antigravity and OpenCode, as `overseer status` does.

## Who can reach it

**The panel** listens on `127.0.0.1` only, and shows and does nothing without the key in the URL that `overseer panel` prints. The browser keeps the key, and the disk only its digest. A video clip is played from an address of its own, because the browser cannot send the key there: the panel gives it only to who has the key, nobody can guess it, and it stops working when the panel closes.

A page of the project that you put on the list opens without the key too, at an address that nobody can guess. Who has that address can read the page and the web files (such as styles, scripts, images and `.json`) in its folder and below, until you remove it from the list. Hidden files and other kinds are never sent. Its scripts run in a sandbox: they reach neither the panel nor its key, and load nothing from the internet. A page at the top of the repository has the whole repository as its folder, so give it one of its own.

Who has the key can give orders to your agents, so do not put it on the internet.

**The Pending Decisions page** listens on `127.0.0.1` only. Answering requires the token in the URL that Overseer prints, which the browser tab keeps when you reload; other processes on your machine can read the page. A decision without options is answered in writing. An answer belongs to the question it was given to: when an agent changes the question, it is open again, and a page that still shows the old one asks you to reload.

## What leaves your computer

The agents talk to their own services, as they do without Overseer. Overseer has no telemetry. While the panel runs it asks GitHub, at most every 6 hours, which release is the last one, and tells nothing about you or your projects; [this can be turned off](panel.md#updates). A service that you [connect](panel.md#connect-a-service) hears from the agents, not from Overseer. Apart from your Git remote, it writes to the push service of your browser if you turn alerts on, and to GitHub if you have the stories delivered as pull requests: the title of the story, when it is done, which agents built and reviewed it, and your verify command.

**Alerts go through the push service of your browser** (Google's for Chrome, or that of Mozilla, Apple, Microsoft or the maker of the phone), and only after you turn them on, for each device. The browser names the service, and Overseer writes to it only when it is on the internet, never to an address in your own network.

What goes through it is an empty message, signed with a key that Overseer makes for that: no text, no project name, and no address of yours. The service can tell that something was sent to that browser, and when.

The device then asks the panel what happened, over your own network; when it cannot reach it, it says only that Overseer needs you. The panel keeps the address of the device and a digest of its secret.

Alerts need the `openssl` command, which macOS and most Linux systems have.

**The keys and logins of the services that you connect** are kept by each CLI, where it keeps them without Overseer. A key that you type in the panel goes to the CLI and is not kept. It goes in a way that other programs cannot see, except with Antigravity, OpenCode and Devin, whose commands take a key only on the command line, where the other programs of this computer can read it for a moment. For a login, Overseer starts the login of the CLI, shows you its link, and hands back the address that you paste to it, on this computer only.

**The email address of each account** comes from the login file of `claude` and of `codex`, from `agy login --status`, from `opencode auth list`, and from `devin auth status`. The panel shows it, and Overseer does not keep it or send it anywhere else.
