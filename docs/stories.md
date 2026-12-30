# Epics and stories

A run can go **step by step**, following [the guide](how-it-works.md#the-guide-of-a-project), or **story by story**. Both stay available, and you choose at each start.

Story by story, the work has two sizes. An **epic** is a larger result that you want, such as "People can pay online". The phases of your guide become epics by themselves, and you add your own. A **story** is a small piece of an epic that works by itself.

Epics are built one at a time, in their order. An agent first writes out all that there will be. When the turn of the epic comes, another turn divides it into stories by that text, and the agents build those one after the other. Only they read the code. Each story is written, checked and reviewed like every other work of a run, and they are delivered in their order. A nonstop run can also have [several agents](#how-they-are-delivered) build at the same time.

[Start](#start) · [Tell Overseer what you want](#tell-overseer-what-you-want) · [Epics](#epics) · [What a story says](#what-a-story-says) · [The plan](#the-plan) · [Your own stories](#your-own-stories) · [Comments](#comments) · [How they are delivered](#how-they-are-delivered) · [When one needs you](#when-one-needs-you)

## Start

**In the panel,** choose "Story by story" in the card that starts a run. The Plan page then has the stories on a board, and next to them the epics.

| Column | What is in it |
| --- | --- |
| **Backlog** | For later: the epics that are not divided yet, and what the agents noticed on the way |
| **Planned** | Written, and waits for another story to be done |
| **To do** | Can start now, the next one on top |
| **Working** | Being built or checked, with how far it is |
| **On hold** | Needs you: a question to answer, or a pull request that is yours to merge |
| **Done** | Merged or finished, the last one on top |

Nothing is moved by hand: a story changes its column when something happens to it. What is on hold does not stop the others. A plan that waits for your approval is above the board until you have read it. A column folds with the arrows at its top to give the others room, and the page keeps that. An empty one is folded, and opens when a story comes. On a phone one column fills the screen, and it begins with what needs you. Each story says its epic, with a color of its own, and the board can show only one epic.

![The Epics tab of the panel: the epic that is built now with its bar, those that come next with the arrows that move them, and one that is done](overseer-epics.png)

**In the terminal:**

```bash
overseer continue --stories             # divides the next epic, or builds the next story, and ends
overseer continue --stories --always    # one after the other, epic after epic
overseer stories                        # shows them
overseer stories epics                  # shows the epics
```

In a session it is `/stories start`, `/stories nonstop` and `/stories`.

| | One story | Nonstop |
| --- | --- | --- |
| The epic has no stories yet | Divides it, and ends so that you can read the stories | Divides it, and begins with the first |
| There are stories | Builds the next one, and ends | Builds all of them, divides the next epic, and goes on |
| Every epic is done | Proposes a new one for you to approve | Proposes a new one, and waits until you approve it |

Something has to say what you want: a guide, an epic or a story. Without any of them a run does not start, because an agent could only guess. "Write the guide" has an agent write one from a few words of yours, and you read it before anything runs. One epic with only a title is enough too.

## Tell Overseer what you want

You do not have to write the stories. The field at the top of the Plan page opens a conversation: say what you want in your own words, such as "The harbor looks empty when it rains". You are the client, and an agent answers as the product owner. It looks at the guide, the documents, the pictures and the plan, and on the web when that helps. The answer is short, with what matters most first. Ask when you want the details.

It is asked to leave the code to the agents that build. When something depends on what only the code tells, it says so, and whoever builds the story finds that out first.

When there is something to build, the answer has a proposal: new stories, ideas from Backlog, changes to stories that nobody began, also in what they wait for, or a new epic when it takes many. Press one to read all of it. When a story has a question for you, choose the answer right there, or later on the story.

**Nothing is in the plan until you press "Add to the plan".** To have it different, say so in the same field, and a new proposal takes the place of the last one. "Not now" leaves it. When the plan went on meanwhile, such as when an agent began with a story that would change, the proposal says so, and "Look again" has it made anew.

What you add counts as [your own](#your-own-stories). Overseer does not take a story out and does not move one: you do that in the plan.

Each answer is one turn of one agent and takes from its quota, also while a run goes on and while nothing runs. Whoever has quota and nothing else to do goes first. Its model is under "Roles and effort" on the page of the agent, as "Product owner". When nobody can answer, the conversation says why, and "Try again" asks once more.

"Write it yourself", in the same place, adds a story or an epic as you write it, without an agent. The conversation is only in the panel.

## Epics

**Yours.** "Add an epic" under ["Write it yourself"](#tell-overseer-what-you-want), or `/stories epic add People can pay online`. A title is enough. Say as much more as you like, such as its goal and when it is done, and choose when it is built. What you leave out is written by an agent. The guide stays as it is.

**From the guide.** The first plan makes an epic of each phase of your guide. Those that are closer are written out in full, and the ones after them have a few words on what they bring. A phase that you write into the guide later is added when the next epic is divided.

**In the order that you choose.** Move those that are still to come up or down, edit them, or take them out. One that you take out does not come back from the guide.

**What an epic says.** All that there will be, in the words of whoever uses the project and without code. Somebody who has never opened the project could divide it into stories from this alone. It has:

- its goal, in one sentence
- why it comes now
- what there will be, part by part, and how each part behaves
- what you have decided about it already
- what is still to decide, with the answers to choose from. The story that needs it first asks you
- what is not in it
- when it is done

An agent writes that from your guide, the documents that it names and what you decided. It does so long before the epic has its turn: the epic that is being built and the next four are always written out, so you have time to read and edit them. Those further away have only a summary and say so. "Write it out now" on the page of one brings it forward (`/stories epic write <number>`, or `all`). Agents write between two stories of a run, also while CI or the checks have one. What you wrote yourself stays in it.

 A line of "Done when" is ticked off when the stories that it needs are done.

Open an epic to read that, with how much of it is done, its stories, who built and reviewed them, what you decided, and what happened when. Its stories are only made when its turn comes, so that they start from what is there by then. You can put stories of your own into it before that, and the agent plans the rest around them.

**When it is done.** Once all its stories are done and nothing that came up in it is left to decide. When an agent finds a bug or has an idea on the way, that waits on the page of the epic until you add or dismiss it, and the epic stays open until then. The run does not wait for you: it goes on with the next epic. What you add is built first.

A long epic is divided in parts: the first stories, and more when those are done. When the project already has all that an epic asks for, it is marked as done and the next one has its turn.

## What a story says

A story has one scope: one result that can be reviewed, merged or undone without the others. The planner is told to split what would need an "and" in its title, and the reviewer sends back work that belongs to another story.

When a story changes what people see, what has to be true at its end is also about all of it together, and not only about its parts.

What moves is drafted first. For a motion that somebody has to design, such as an attack, a scene or the way from one screen to another, the agents are told to make a clip of all of it before they build anything, in the quickest way, and to ask you whether it is to move like that. The clip and what made it stay in the project. Whoever builds the motion takes its times and its movement from there, and the review compares both. What only repairs a motion, or repeats one that you approved, needs no draft.

Open one to read it: why it is worth doing and what is there today, what there will be, what is not part of it, and a list of what has to be true when it is done. Later it also has who built and reviewed it, and its pull request.

You can edit all of it until an agent begins with it. The agent that builds a story and the one that reviews it both get your version.

## The plan

You read the plan before anything of it is built: approve it, change a story, take one out, or say what you want different and it is planned again.

A nonstop run begins without asking when the epic is yours or comes from your guide, because you wrote that. When no epic is left, an agent proposes one, and that waits for your approval.

A question that only you can answer is part of the plan, with the answers to choose from. The one that the planner recommends is green. That story waits for you, and the others go on.

You choose each thing once. A new story that needs a choice, or the result of a story that is not finished, comes after that one. When an agent finds out while it builds that another story asks you the same already, its story goes on after that one instead of asking again.

If you do not answer, nothing is lost: the story stays in the list. A nonstop run builds the others, then divides and builds the next epic. It goes no further than that while a story of an earlier epic waits for you.

## Your own stories

Add one at any time, also while a run goes on: [tell Overseer what you want](#tell-overseer-what-you-want), press "Add a story" under "Write it yourself" or on the page of an epic, or type `/stories add The bell rings at each full hour`. It is built before the ones that the agents planned. A title is enough, and a description helps.

You choose the epic that it belongs to, or none. In an epic that is still to come, it waits for the turn of that epic.

If you do not say when it is done, the agent that builds it decides that first, and the review holds it to that.

While they work, the agents also notice things that do not belong to the story. They leave them as ideas in Backlog, each with what is there today, what to do and why. An idea stays there until you add it to the list or dismiss it, and nothing is built of it before. When a story asks you about a picture, a clip or a sound, whoever reviews it gets the ideas that wait. A fault that the story brought, or that it promises to change, sends the work back before you see it. One that was there before does not: the question names it, with the idea that waits for it. You can also open one and edit it first.

Some ideas are a detail of a story that is still to come, such as a test for it. The agent says which one, and "Add to #9" makes the idea a task of that story: whoever builds the story does it too, and the review looks for it. "Own story" puts it into the list instead, and in its window you can choose any other story. A story that was begun meanwhile takes no more tasks, so the idea becomes a story of its own. A task can be taken out again until then.

## Comments

Under each story is what was said about it, by you and by the agents. A card on the board shows how many comments its story has.

**Yours.** Write one in the window of the story, or with `/stories comment 7 Keep the stars small`. What you ask for there is part of the story:

- A story that nobody has begun: the agent that builds it reads your comment first.
- One that an agent works on: Claude and Codex read it while they work, as soon as the command that they are in ends. The others get it in the next step.
- One that waits for CI or for the merge: an agent reads it before anything is merged, and what it changes is checked and reviewed again. If another story is being built just then, that one is finished first.
- One that is done: the comment only stays there. To have something changed, add a story.

The agent answers in a few sentences what it did about it, or why not, and you get an alert if you are not at the panel. Until an agent has read a comment you can edit it or take it back.

**From the review.** When a reviewer sends a story back, each problem that it found is in the list, in plain words. Below it is what the author did: "Fixed", with what is different now, or "Not changed", with the reason.

The next reviewer gets the reasons for what was not changed, so that it can accept them or insist. What the author says to have fixed is not told to it: it looks at the code itself.

**When it keeps coming back.** At the third time in a row, an agent that neither built nor reviewed the story reads it, all that the reviews found, and the work. It changes nothing and approves nothing. It says why the story does not get through, and chooses one of these:

- The story goes on, with an instruction for the author and the next reviewer.
- Another agent goes on with it.
- A fault that was there before the story is taken out of it, and is an idea in Backlog. You decide whether something is done about it.
- You are asked, with the answers and the one that it would take. It does that when the way out changes what people get, or what the story promises.

What it says is among the comments of the story. This happens once for each story. When the review sends it back again after that, the story waits for you. Your own word on a story, as a comment or an answer, begins the count anew. With only two agents, the one that reviewed the story does this. When nobody can, the author gets the findings as before.

**From one story to another.** An agent that finds out something that another story needs, such as that a part of it is there already, leaves a note on that one. Whoever builds it reads the note first. The agents write nothing else here: that one has begun or ended is on the board.

## How they are delivered

You choose it on the Settings page of the panel, and it is remembered for the project. A run keeps to what it began with.

**Straight to the branch.** Each story is a commit or a few on the branch where you are. It is pushed when `auto_push` is on, as in any other run.

**As a pull request.** Each story gets a branch of its own (`overseer/…`) and one pull request on GitHub. Overseer waits for your CI:

- CI passes: the pull request is merged by you or by Overseer, whichever you chose. After that the local branch goes away.
- CI fails: the end of its log goes to an agent, which fixes the cause. The fix is checked and reviewed again. After 3 fixes the story waits for you.
- CI was stopped, takes more than 2 hours, or did not run at all, as when the account has no minutes left: the story waits for you.
- The repository has no CI for pull requests: the checks and the review on your computer are what counts. Overseer makes sure of that for 45 seconds with the first pull request of a run, and for a few seconds with those after it. If the branch has workflows for them and none starts, Overseer does not merge.

**Where the checks run.** You choose on the Settings page where your `verify_command` runs, also while a run goes on:

| | |
| --- | --- |
| **In the project** | Before the review, in the folder where the agents work. They wait while it runs. This is how it is until you choose |
| **In a copy** | In a copy of the project, while another agent reviews the story and the next one is built. A story gets its pull request once its checks pass and it is approved |
| **Only in CI** | Not on this computer. The agents don't wait, a mistake shows up later, and each fix runs your CI again, which may cost minutes there. It is only there for a repository with CI for pull requests |

If your CI runs the same commands as your `verify_command`, one of the two is enough. A repository without CI for pull requests has the checks on this computer as its gate: nothing is merged before they passed.

**In a copy.** The copy has the commit of the story, and what Git ignores as it was then, such as installed packages and `.env`. So nothing is installed again. It is made in the private folder of Overseer for the project, and removed when the checks are over. One that failed stays until the story is checked again or the run ends.

- The checks of one story run at a time. When several wait and each is built on the one before, the last one is checked for all of them. If that fails, each is checked by itself.
- When the checks fail, the end of what they printed goes to an agent, as when they fail in the project. It also gets where all of it is, and where the copy is, to read the logs that the checks wrote there. When they ran on another computer, only what they printed is here. The stories on top of that one are checked again after the fix.
- The first time, the agents wait until the checks passed in the copy once. If they fail there and pass in the project, something depends on the folder it is in: they go on running in the project, and Overseer says so. "Try a copy again" on the Settings page gives it another chance.
- Checks that use something outside the folder, such as a database or a fixed port, share it with the agent that builds meanwhile. Leave those in the project, or give each folder its own. A tool that was installed with the full path of the project may look at the project and not at the copy.
- It is for pull requests that Overseer opens on GitHub. Otherwise, or when the command has `{plan}` or `{task}`, the checks run in the project.

**On another computer.** What runs in a copy can run on another computer of yours, so that this one stays free for the agents. Choose "Add a computer" on the Settings page, and give it a name and what you type after `ssh` to log in there. Then "Checks on" in the run settings says where they run, for example Mac or PC. You can change it at any time: what runs on one of them ends there, and begins on the other.

**All** has every computer of the switch check stories at the same time, one story on each. When only one story waits, the quickest computer that is free takes it, by how long the last ones that passed took on each. When the checks of a story fail while the one under it is still checked, the result waits for that one, because the mistake may be there.

- Each commit is sent there with `git push`, with its history, into `.overseer-checks/` in your home directory. That folder stays, so what the checks install or build there is used again. What Git ignores, such as `.env`, is not sent, and neither are the files of Git LFS.
- Overseer uses your own `ssh`, with its configuration and keys, and keeps no key or password. Log in once from a terminal first.
- Install there what the checks need, once. They run in your login shell, so what is only in the `PATH` of your profile is found. On Windows they run in Linux when it is installed (`wsl --install`), or else in the Bash of Git for Windows.
- When that computer does not answer, or the connection ends in the middle, the checks run here at once, and the next ones go there again. The panel says so. Only checks that ran to their end count.
- The first time, checks that fail there run here too. If they pass here, something is missing there: they stay here, or with All on the others, and Overseer says so. Choose that computer again once it is fixed.
- The Settings page shows for each computer, also for this one, how much of the processor is in use, and how much memory and storage is free. It asks again every 15 seconds while you look at it. A container shows its own share, and one that is off says that it does not answer.
- When you need that computer for something else on workdays, turn on "Leave PC alone while you work" under its name on the Settings page, and say from when to when. From Monday to Friday nothing of Overseer goes there in these hours, also with All on. What runs there when they begin ends, and starts again on another computer or here. It is for all your projects, and goes by the clock of the computer that Overseer runs on.

**While CI or the copy checks.** A nonstop run does not wait for either while there is another story to build. It begins the next one, and looks at them in the background. Once that one is built it goes to CI too, and another one begins. CI has up to four stories at the same time, and they are merged in their order. When there is no room, up to two more are built, each on top of the one before, and go to CI as soon as they can. When git cannot bring a story together with those that CI has, an agent does that at once. If the story was built on top of another one that is not merged yet, it waits for that one first, and what is built meanwhile goes after it. After CI fails it has no more than two for a while, because those on top of the one that failed have to go through it again:

- When Overseer merges, each story begins on top of the one before it, so it has what that one made. Its pull request says so, and shows the changes of both until the first one is merged.
- If the first one is merged as CI saw it, the second one goes after it without another run of CI. CI runs again if the first one had to be fixed, if something else was merged meanwhile, or if the rules of your repository ask for checks on the last commit.
- GitHub runs no CI on a pull request with a conflict, and it sees one in each story that is on top of one that was merged. So a story gets what was merged under it as a parent, next to its own work, before its pull request opens. No file is different after that.
- If CI fails, or you comment on a story that is in CI, an agent goes back to it once the one that is built now is ready. A check that fails for both is first a matter of the first one.
- If the first one ends up waiting for you, the second one goes on without it. That one's work is taken out of the branch, an agent and the reviewer look at what is left, and the story gets a new pull request. A story that needs the other one ("After …") waits with it instead.
- When you merge, each story begins from your branch, because a pull request may wait for you for long.
- If your repository allows nothing but rebase merges, the second one goes to CI once the first one is merged.
- When there is nothing left to build, the run waits for CI. A story that you add then, or an answer that you give, begins at once.

**Several agents at the same time.** One agent builds, and the next story begins after that. With "Agents at the same time" on 2 or 3, each of them builds a story of its own meanwhile, and has it reviewed. A story goes to an agent that does nothing else, if there is one, and one agent writes three stories at once only when nobody else can take the third. You choose it where you start a run, in its settings while it goes on, or in the terminal. A higher number counts at once, and with a lower one each agent ends its story first. Checks that failed in the copy are fixed in a worktree too, unless the story is on top of another one or has its pull request already. While the run has an agent on a story of its own, for example to fix what CI found, what the others built waits for it. With 3 agents up to four stories may wait like that before no other one begins, and with 2 agents up to two. Overseer says when it comes to that.

- Each works in a worktree of its own, in the private folder of Overseer for the project (`~/.local/state/overseer/projects/<id>/hands/`). It is made once, with what Git ignores, such as installed packages and `.env`, and it stays for the next story. Your own folder is free meanwhile.
- They push nothing and run no checks of the project. The run takes what each one built, puts it on top of what was built before it, has it checked in a copy or in CI, and merges it, one after the other as before.
- Two stories may change the same lines. The one that is ready later goes back to an agent then, which brings the two together, and that is checked and reviewed again. The reviewer is told which commit was approved before. It judges what is new since, and sends the story back for something older only when that is critical.
- Two things need no agent for that, and no other review: the list of decisions, where each story has its own entries, and notes in Markdown to which both only added lines. The story has all of it then, and only its checks run again. So it helps when your guide has a line of its own for each piece of work, and no paragraph that sums all of it up.
- A story that needs what another one makes ("After …") begins once that one is built and in its checks, on top of it, and is merged after it. One that needs no other goes first. When the one under it has to be fixed, the agent ends its own story, and that gets the fix before it is checked. When the one under it ends up waiting for you, the story that was built on it waits too. The agent that divides an epic writes down which ones do, and the plan shows it, so you can have it changed before you approve it. When each story that is left waits like that, the other agents have nothing to do, and the overview says which stories or answers they wait for. An idea that you take from Backlog gives them work meanwhile.
- Each one takes another agent if it can, and the review of a story goes to one that did not build it. Two that build use up the limits about twice as fast. With only one agent left the stories still go side by side, with that one in each.
- An agent that is free, such as Devin with the models that take nothing from your plan, takes no place while another one that builds has quota and nothing to do. One more begins then, so with 3 up to four work. What is free is often slow, and the quota of the others would end unused meanwhile. With 1 it stays one, and also when you had one agent take every turn.
- While an agent plans the next epic, the others go on: with a story that you answered or added, or one that is still under way. The planning takes one of the places. What they build meanwhile is merged once the plan is there.
- After a new `verify_command`, the first story is built alone, until its checks passed in a copy once.
- It is for a nonstop run, with pull requests that Overseer merges, and checks that run in a copy or in CI. Otherwise one builds after the other, and Overseer says why.
- What uses something outside the folder, such as a database or a fixed port, is shared by all of them. Leave it at 1 if two would get in each other's way.
- `/pause` lets each one end its turn, and `/stop` stops all of them. The next run goes on where each one was.

Overseer merges only the commit that was approved here and passed there, with the rules of your repository: it does not get around a protected branch. If GitHub asks for something else, such as the approval of a person, the pull request waits for you.

When GitHub or the network does not answer, the pull request stays in the line, and a nonstop run looks again until it does. After about 5 minutes it tells you so, with the reason, and looks every 2 minutes. If your login of `gh` ended, that is where you see it.

This needs [the GitHub CLI](https://cli.github.com) (`gh`), logged in with an account that may push. On another service, or without `gh`, Overseer pushes the branch and shows the link where you open the pull request; then you merge it yourself.

From the terminal:

```bash
overseer continue --stories --deliver pr --merge you
overseer stories deliver main
overseer stories checks copy
overseer stories agents 2
```

## When one needs you

A story that needs you is set aside, with the reason, and the run takes the next one that does not depend on it. You get an alert if you turned them on. Its work is kept on its branch. When it asks you to decide about something it made there, such as a drawing, the question stays with the story and shows it, whatever branch the checkout is on. The story goes on when you answer. If you answer while the agent still works, it goes on with that at once. An agent that fixes what a review or the checks found may ask you too, such as when the review wants something else than the story says. So may the one that finds out [why a story keeps coming back](#comments).

A file that is not committed and that the branch of the story has too, with something else in it, also sets the story aside, because git would have to overwrite yours. The reason names the file. When both are the same, the run goes on by itself.

Until something new comes, no agent begins it again. A question may get lost, such as when somebody takes it out of the file of the decisions. Then an agent looks once more, and if it stops for the same, the question stays with the story until you answer it.

A story that asks nothing, and only could not be finished, is tried again when you comment on it or change its text, because an agent has something new to go by. Without anything new, "Try again" does it. A comment on a story that has a question goes along with your answer.

Answer it in the panel, where the window of the story has the question as it is among what waits for you: the pictures, the answers, and a field for your own words. In the terminal, answer with `/stories reply 4 The bell of the ship` (`/stories reply 4 A` when it offers answers), and it goes on before the others. An answer without text has it tried again.

A story that waited gets what was merged meanwhile before an agent goes on with it. When both changed the same place, the agent brings that together first, and the reviewer sees only the work of the story. With more than one agent at the same time that happens in a worktree, so nothing else waits for it. A question that another story left open is not taken for one of this story.

When an agent leaves a decision for you that no story waits for, your answer becomes a story of its own, in the epic of the story that asked. You can edit it or take it out like any other.

An answer that leaves nothing to do, such as "It stays as it is", ends the question, and no story is made of it. The agent that asks marks such an answer. The page of the epic keeps it under what you decided. When you write something along with it, it becomes a story as before.

Such a decision is in the panel, with its pictures, as soon as the story is built, and stays there until you answer it. The checkout may be on any branch meanwhile, and the story need not be merged yet.

Many answers only have to be written down, such as the name that you chose for a place. The agent that builds the first of these gets the others too, and records those that ask for nothing else in the same change: one check, one review and one pull request for all of them. They say "Goes with" and the name of that story, and are done when it is. An answer that asks for a change of anything else stays a story of its own.

After 3 stories in a row that could not be finished, a nonstop run rests for 30 minutes or until you answer, because then something else is probably wrong. Stories that ask you something do not count: the run goes on with the ones that need nothing from you.

## When something breaks

A nonstop run is meant to get through a night, so what fails on its own does not end it:

- **The program of an agent ends without an answer, or takes too long.** Another agent takes the turn over at once, though never one that would review its own work. The one that failed goes last for 10 minutes.
- **A hook of your repository does not let a commit through.** An agent gets what the hook said, and fixes that. After 2 tries the story waits for you. Its work is kept on its branch, in a commit that is only on your computer and that the hooks did not see. It is taken apart when the story goes on, so they see all of it then.
- **The plan of an epic cannot be made.** The run rests, and tries again after 30 minutes or as soon as you change something in the plan.

When you deliver straight to the branch, there is no other place for unfinished work. If a story has some, the run ends there instead of building the next one on top of it, and the next run goes on with it. A story that the review keeps sending back waits for you there, and a nonstop run waits with it.

If you stop a run in the middle of a story, the checkout stays on the branch of that story, and Overseer says so. The next run goes on with it.

## Commands

| In a session | What it does |
| --- | --- |
| `/stories` | Shows them: what needs you, what is being built, and what comes next |
| `/stories <number>` | Shows all of one |
| `/stories start` / `/stories nonstop` | Builds the next one, or one after the other |
| `/stories add <story>` | Puts one of yours before those that the agents planned |
| `/stories approve` / `/stories change <what>` | Accepts the plan, or has it made again |
| `/stories reply <number> [answer]` | Answers a story that waits for you, or has it tried again |
| `/stories comment <number> <text>` | Says something about a story, for the agents that build and review it |
| `/stories remove <number>` | Takes a story or an idea out |
| `/stories epics` / `/stories epic <number>` | Shows the epics, or all of one |
| `/stories epic add <title>` | Adds one of yours. What comes after a `\|` is its description |
| `/stories epic write <number>` / `all` | Has an agent write out all that an epic brings, or every one that is only a summary |
| `/stories epic up <number>` / `down` / `remove` | Has it built earlier or later, or takes it out |
| `/stories move <number> <epic>` | Puts a story into another epic, or into none with `0` |
| `/stories ideas` / `/stories take <number> [story]` | Shows what the agents noticed, and adds it to the story it belongs to, or to the one you say. With `0` it is a story of its own |
| `/stories merged <number>` | Says that you merged a branch that Overseer cannot look at |
| `/stories deliver <main\|pr>` / `/stories merge <you\|overseer>` | Changes how they are delivered, and who merges |
| `/stories checks <here\|copy\|ci>` | Runs the checks of a pull request in the project, in a copy while the agents go on, or only in CI |
| `/stories agents <1\|2\|3>` | How many agents build at the same time, each a story of its own |
| `/stories computer <name\|here\|all>` | Has the checks in a copy run on another computer of yours, here again, or on all of them. Without a name it shows them |
| `/stories computer add <name> <address>` / `remove <name>` | Adds a computer, by what you type after `ssh`, or takes one out |
| `/stories computer hours <name> <08:00-20:00\|off>` | Leaves a computer alone in these hours, Monday to Friday, because you need it for something else |

From the shell it is `overseer stories …`, and `overseer --json stories` for scripts.
