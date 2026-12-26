# Stories

A run can go **step by step**, following [the guide](how-it-works.md#the-guide-of-a-project), or **story by story**. Both stay available, and you choose at each start.

Story by story, an agent first divides the next phase of your guide into stories: small pieces that work by themselves, each with a sentence that says when it is done. Then the agents build them one at a time. Each one is written, checked and reviewed like every other work of a run, and delivered before the next one begins.

[Start](#start) · [The plan](#the-plan) · [Your own stories](#your-own-stories) · [How they are delivered](#how-they-are-delivered) · [When one needs you](#when-one-needs-you)

## Start

**In the panel,** choose "Story by story" in the card that starts a run. The Stories page then shows the phases, what is being built and how far it is, what comes next, and what is done.

**In the terminal:**

```bash
overseer continue --stories             # plans the phase, or builds the next story, and ends
overseer continue --stories --always    # one after the other, phase after phase
overseer stories                        # shows them
```

In a session it is `/stories start`, `/stories nonstop` and `/stories`.

| | One story | Nonstop |
| --- | --- | --- |
| No plan yet | Plans the phase, and ends so that you can read the plan | Plans the phase, and begins with it |
| There is a plan | Builds the next story, and ends | Builds all of them, plans the next phase, and goes on |
| Everything is done | Proposes a new plan for you to approve | Proposes a new plan, and waits until you approve it |

## What a story says

A story has one scope: one result that can be reviewed, merged or undone without the others. The planner is told to split what would need an "and" in its title, and the reviewer sends back work that belongs to another story.

Open one to read it: why it is worth doing and what is there today, what there will be, what is not part of it, and a list of what has to be true when it is done. Later it also has who built and reviewed it, and its pull request.

You can edit all of it until an agent begins with it. The agent that builds a story and the one that reviews it both get your version.

## The plan

You read the plan before anything of it is built: approve it, change a story, take one out, or say what you want different and it is planned again.

A nonstop run begins without asking when the phase comes from your guide, because you wrote that. It waits for your approval when the plan is an idea of the agents: when the guide has nothing left, or when the project has no guide.

A question that only you can answer is part of the plan, with the answers to choose from. The one that the planner recommends is green. That story waits for you, and the others go on.

If you do not answer, nothing is lost: the story stays in the list. A nonstop run builds the others, then plans and builds the next phase. It goes no further than that while a story of an earlier phase waits for you.

## Your own stories

Add one at any time, also while a run goes on: "Add a story" in the panel, or `/stories add The bell rings at each full hour`. It is built before the ones that the agents planned. A title is enough, and a description helps.

If you do not say when it is done, the agent that builds it decides that first, and the review holds it to that.

While they work, the agents also notice things that do not belong to the story. They leave them as ideas at the end of the page, each with what is there today, what to do and why. An idea stays there until you add it to the list or dismiss it, and nothing is built of it before. You can also open one and edit it first.

## How they are delivered

You choose it at the start, and it is remembered for the project.

**Straight to the branch.** Each story is a commit or a few on the branch where you are. It is pushed when `auto_push` is on, as in any other run.

**As a pull request.** Each story gets a branch of its own (`overseer/…`) and one pull request on GitHub. Overseer waits for your CI:

- CI passes: the pull request is merged by you or by Overseer, whichever you chose. After that the local branch goes away, and the next story begins from what was merged.
- CI fails: the end of its log goes to an agent, which fixes the cause. The fix is checked and reviewed again. After 3 fixes the story waits for you.
- CI was stopped, takes more than 2 hours, or did not run at all, as when the account has no minutes left: the story waits for you.
- The repository has no CI for pull requests: the checks and the review on your computer are what counts. If the branch has workflows for them and none starts, Overseer does not merge.

Overseer merges only the commit that was approved here and passed there, with the rules of your repository: it does not get around a protected branch. If GitHub asks for something else, such as the approval of a person, the pull request waits for you.

This needs [the GitHub CLI](https://cli.github.com) (`gh`), logged in with an account that may push. On another service, or without `gh`, Overseer pushes the branch and shows the link where you open the pull request; then you merge it yourself.

From the terminal:

```bash
overseer continue --stories --deliver pr --merge you
overseer stories deliver main
```

## When one needs you

A story that needs you is set aside, with the reason, and the run takes the next one that does not depend on it. You get an alert if you turned them on. Its work is kept on its branch.

Answer it in the panel, or with `/stories reply 4 The bell of the ship` (`/stories reply 4 A` when it offers answers), and it goes on before the others. An answer without text has it tried again.

After 3 stories in a row that need you, a nonstop run rests for 30 minutes or until you answer, because then something else is probably wrong.

When you deliver straight to the branch, there is no other place for unfinished work. If a story has some, the run ends there instead of building the next one on top of it, and the next run goes on with it.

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
| `/stories remove <number>` | Takes a story or an idea out |
| `/stories ideas` / `/stories take <number>` | Shows what the agents noticed, and makes a story of it |
| `/stories merged <number>` | Says that you merged a branch that Overseer cannot look at |
| `/stories deliver <main\|pr>` / `/stories merge <you\|overseer>` | Changes how they are delivered, and who merges |

From the shell it is `overseer stories …`, and `overseer --json stories` for scripts.
