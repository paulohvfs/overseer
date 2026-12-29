# How it works

## Which agent gets the turn

Overseer reads live usage from Claude Code, Codex, Antigravity and OpenCode, computes a composite `balance_score` combining 5-hour headroom and weekly headroom, and works out for how many turns of the kind that comes next each provider has room.

Each one gets a part of the work as large as that: with room for three reviews in one and for one in another, the second does one of four. The last 20 turns of each kind count, in every repository that uses the account. One that never worked gets a turn soon, and its cost is known from then on. A second review of the same work stays with the agent that sent it back, and a fix with the one that wrote it. When that one writes two other stories at that moment, another agent takes it, if one can.

A built story that has a conflict with another one is little work, and the stories after it wait. So an agent whose builds usually take more than twice as long as those of the quickest gets that only when nobody else can. With more than one agent at the same time it is done in a worktree, and the others are checked and merged meanwhile.

For that it measures what each turn takes: the usage after it, less the usage before. A build may take 3% of the 5 hours of one subscription and more than half of those of another, and a review usually takes less, so the two are measured apart. When turns of the same account overlap, they share what was used in that time: with two at work, each counts half of it. A turn that could not be measured has its share too. The average of the last 20 of each counts, for the account, in every repository. A turn that changed nothing and only says that it waits for you does not count. Until an agent has done one, it counts as the average of the others. Work that you do with the same account at the same time is counted too.

When one more build would take an agent past a limit, it only gets reviews, until that quota begins again. If nobody else can build, it still does. One whose builds take a whole window builds when a new one begins.

Work that has pictures or clips is reviewed by an agent that can look at them. OpenCode has models that take only text, and says which ones those are. With one of them it reviews such work only when nobody else can, and the run tells you.

OpenCode has a limit for the month too, which counts like the one for the week.

Devin has models that are free and others that take from its plan. So it is [two agents](configuration.md#devin). The free one counts as having as much room as the best of the others, so it gets a part of the work and not all of it. The plan has a limit for the day, which counts like the 5 hours of the others, and one for the week.

A turn uses the last reading of Antigravity, of OpenCode and of Devin, up to 10 minutes old, while a new one is fetched in the background; `overseer quotas` and `/quotas` wait for it.

Claude Code and Codex tell their usage in each turn. While the last reading of one says that its quota is out, Overseer also asks its CLI, at most every 5 minutes, because a provider may give the quota back before the time that it had told. This sends no prompt and uses no quota.

A provider without usage data is used last.

## When an agent hits its limit

Overseer keeps unified cross-provider memory in `.overseer/session.json`. If a provider hits a rate limit (`429`) mid-turn, Overseer snapshots uncommitted changes into a recovery patch, builds a compact handover prompt, and resumes seamlessly on the next provider.

An agent that builds a story gets what was said in the turns of that story, and what you typed lately. The turns about other stories are left out: they were half of what it had to read. An agent that fixes what a review or the checks found gets the whole story again, with your answers and when it is done.

A provider whose login failed is left out in the same way, but only for a minute.

## Cross-review

In autonomous loop mode (`overseer continue`), another provider reviews each commit whenever one is left that did not write any of it.

Overseer commits locally, runs your configured `verify_command` (e.g., `pytest`, `npm test`), dispatches a blind review, sends rejections back to be fixed (a limited number of times, then it pauses), and pushes, when `auto_push` is on, only after tests and review pass.

When the work changes what people see, the reviewer looks at its pictures before the code, all of a picture before its parts. It sends back what is covered, what cannot be told apart, and pieces that belong to nothing, also when the task does not name them.

The reviewer also looks at security: what comes from outside and gets into a command, a query, a path or a page as it is, an access that nobody checks, and keys, passwords or personal data in the code, the tests or the logs. It has to say who can use such a mistake, and how, before it sends work back for it. Overseer itself [looks for keys](safety.md#what-it-pushes) before each commit and each push.

When the author leaves something as it is that a reviewer of a [story](stories.md#comments) sent back, the next reviewer gets the reason. A story that is sent back three times in a row goes to [an agent that had no part in it](stories.md#comments), which finds out why and says how it goes on.

The loop has no step limit unless you pass `--max-steps`. See also [when no other provider is left](#when-no-other-provider-is-left).

## When no other provider is left

With one provider installed, or with quota left only on providers that wrote part of the work, the loop goes on by itself:

- One of those providers reviews the commit, in a new, read-only session that does not get the conversation in which the work was done. The one that wrote last is chosen only when no other can.
- When none of them can either, because of its limits or because you chose that it does not review, a nonstop run waits for the first one that is back. What is built stays as it is, and nobody builds it again. Letting an agent review on the Agents page, or turning cross-review off, ends the wait.
- Overseer decides this again at each review. As soon as a provider that wrote none of the work has quota again, that one reviews.
- When such a review starts, and when it approves, Overseer says that the reviewer wrote the work. The verify command runs as always.
- It is weaker than a cross-review: a model tends to miss its own mistakes. What was approved this way is not reviewed again later.
- When no provider has quota, the loop pauses.

## The guide of a project

A guide is a document in the repository that says what is done and what comes next. Every turn gets its beginning (3500 characters), and `overseer continue` without a goal follows it.

`state_file` in `overseer.json` names it. Without that, Overseer takes the first of these that exists in the root of the repository or in `docs`, with any capitals, and says which: `PLAN.md`, `project-state.md`, `TODO.md`, `ROADMAP.md`, `next-steps.md`, `tasks.md`, `plano.md`, `estado-do-projeto.md`. The panel shows its open boxes (`- [ ] …`), or the list under a heading such as "Next", as the next tasks.
