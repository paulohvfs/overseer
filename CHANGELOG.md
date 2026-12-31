# Changelog

What changed for people who use Overseer. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/): while the major version is 0, a minor version may change behavior.

## [0.18.0] - 2026-12-30

Keys and passwords stay out of commits and pushes, an agent finds out why a story keeps coming back, and you tell Overseer what you want in your own words. Several agents at the same time wait less for each other. Devin joins the team.

### Added

- Devin works in the team too, as two agents with one login. **Devin** has the models that are free for your account, so it has no limit of 5 hours or week, and it writes. **Devin Plan** has those that take from your plan, and it reviews, also what Devin wrote. When the plan is used up only that one rests. With the CLI of Devin installed and logged in both come by themselves. [Devin](docs/configuration.md#devin)
- `overseer variables hide 'WORK_*'` keeps variables of your terminal from the agents, such as the keys of other work. Agents get what the terminal of the panel has, in every project and for as long as the panel is open. [What agents get from your terminal](docs/safety.md#what-agents-get-from-your-terminal)
- When the review sends a story back three times in a row, an agent that neither built nor reviewed it finds out why. It says how to go on, gives the story to another agent, takes out a fault that was there before, or asks you, with the answers and the one that it would take. It approves nothing, and does this once for each story: when the story comes back again, it waits for you. The panel only told you that the work came back, and you had to find out why. [When it keeps coming back](docs/stories.md#comments)
- Keys and passwords do not get into a commit or to the remote. Before Overseer commits what an agent did, it looks for what looks like a private key, or a key of a service such as AWS, GitHub, Google or Stripe, and an agent takes it out. Before a push it looks through every commit that would go up, also yours, and refuses the push when one has a key. A story waits for you then, and the others go on. You get the file and the line, never the value. `secrets_allowed_in` names the files where one may be. [What it pushes](docs/safety.md#what-it-pushes)
- Tell Overseer what you want, on the Plan page. You write an idea in your own words, and an agent answers as the product owner of the project: it looks at the guide, the documents and the plan, and proposes stories or an epic. Nothing is in the plan until you press "Add to the plan", and it answers also while a run goes on. You had to write each story yourself, or work the idea out with an agent outside of Overseer. "Add a story" and "Add an epic" are still there, under "Write it yourself". [Tell Overseer what you want](docs/stories.md#tell-overseer-what-you-want)
- A computer that runs your checks can be left alone while you work. Turn that on under its name on the Settings page, and say from when to when: from Monday to Friday nothing goes there in these hours, and what runs there when they begin goes on somewhere else. [On another computer](docs/stories.md#how-they-are-delivered)
- The Settings page shows what each computer that runs your checks has free, also this one: how much of the processor is in use, and how much memory and storage is left. One that is off says so. [On another computer](docs/stories.md#how-they-are-delivered)

### Changed

- A notification leaves your phone when you deal with it on the computer, or the other way round. It stayed there until you opened the panel on that device. When something else still waits, the phone shows only that, without a sound. [Alerts](docs/panel.md#alerts)
- The reviewer looks at security too: what comes from outside and gets into a command, a query or a page as it is, an access that nobody checks, and keys or personal data in the code or the logs. It has to say who can use such a mistake, and how, before it sends work back for it. [Cross-review](docs/how-it-works.md#cross-review)
- The panel and the terminal show what Devin Plan has left of its day and of its week, and it stops at your limits as the others do. Devin tells that only on its own screen, so Overseer opens it out of sight for a few seconds and reads it. That takes nothing from the plan. [What is left](docs/configuration.md#devin)
- With several agents at the same time, an update interrupts nobody. Only the run itself changes to the new version, once the checks that run now are over. The agents go on with their turns meanwhile, and each has the new version from its next one on. All of them had to wait until the last one was through, which could take most of an hour. It works from this version on, so the update to it still waits once. [Updates](docs/panel.md#updates)
- With more agents at the same time, failed checks are fixed in a worktree, as a conflict already is. What else is built goes on to its checks and is merged meanwhile. All of it waited until that agent was done, which could take half an hour. When the run ends in the middle of it, the next one goes on with the fix. [How they are delivered](docs/stories.md#how-they-are-delivered)
- With 2 or 3 agents at the same time, one that is free does not keep the others from work. While Devin builds with its free models, one more agent begins when it has quota and nothing to do. Devin often takes the longest, and held one of the places for as long, while the quota of the others ended unused. [Several agents at the same time](docs/stories.md#how-they-are-delivered)
- With 3 agents at the same time, one agent writes at most two stories at once while another one can write the third. A story that somebody began went back to the same agent however much that one had to do, so one could have all three while the others did nothing. What the run itself has to fix goes to somebody who is free too. [How it chooses](docs/how-it-works.md)
- Work with pictures or clips is reviewed by an agent that can look at them. OpenCode has models that take only text, such as GLM-5.3, and could approve a picture that it had not seen. With such a model it reviews that work only when nobody else can, and the run tells you. On its page, the list of models says which ones take no pictures. [Which agent gets the turn](docs/how-it-works.md#which-agent-gets-the-turn)
- An agent that fixes what a review or the checks found can ask you, as one that builds can. When the review wanted something else than the story says, the fix ended without a word of why, and the story counted as failed. Now it waits for you with the question, keeps what was fixed until then, and goes on with your answer. [When one needs you](docs/stories.md#when-one-needs-you)
- With a file of your own for a role (`agent_files`), the agent is told which one counts where it differs from Overseer: who commits, which files the turn may write, and how the answer ends. It got both without a word about that. [Settings](docs/configuration.md)
- An agent that brings two stories together sees in each conflict what was there before both of them, and not only the two versions.
- With several agents at the same time, a story that needs another one begins as soon as that one is built and in its checks, as it does with one agent. It waited until that one was merged, and agents with quota stood still for as long as the checks took. [Several agents at the same time](docs/stories.md#how-they-are-delivered)
- With several agents at the same time, the overview says when agents have no work because every other story waits for the ones under way, or for you. The run says so too, with the names of the stories. Agents with quota left stood still, and nothing said why. [Several agents at the same time](docs/stories.md#how-they-are-delivered)
- When you decide about something that moves, you get a clip of all of it at normal speed, next to the draft that it follows, and no pictures in its place. The agents are told so when they ask you, when they review and when they write a story. [What a decision shows](docs/panel.md)
- A new motion, such as an attack, a scene or the way from one screen to another, begins with a draft: a clip of all of it, made the quickest way, which you approve before anything is built. Whoever builds it takes the times and the movement from the draft, and the review sends back what moves there and stands still in the work. [What a story says](docs/stories.md#what-a-story-says)
- When a story asks you about a picture, a clip or a sound, whoever reviews it gets the ideas that wait in Backlog. A fault that the story brought, or that it promises to change, sends the work back before you see it. One that was there before is named in the question, with the idea that waits for it. [Your own stories](docs/stories.md#your-own-stories)
- A fault that was there before a story, and that the story does not promise to change, no longer sends its work back.
- An answer that leaves nothing to do, such as "It stays as it is", ends the question. It became a story, with an agent, the checks and a review, only to write down that all is well. With a note of yours it is still a story. [When one needs you](docs/stories.md#when-one-needs-you)
- An agent may work on one turn for an hour before it is stopped. It was half an hour, which is short for a slow model. [The time of a turn](docs/configuration.md#the-time-of-a-turn)
- A review that takes longer than 20 minutes goes to another agent, because other stories wait for it. The reviewer knows until when it has time, and gives its verdict before that. One that is late all the same does not get that story again while somebody else can review it. [The time of a turn](docs/configuration.md#the-time-of-a-turn)
- With 3 agents at the same time, up to four built stories may wait while the run is busy with one of its own, and not two. So the others go on longer. When no other story can begin because of that, Overseer says which ones wait, and for what.
- When a story is built and nobody can review it now, such as when only the one that wrote it has quota left and you chose that it does not review, a nonstop run waits for the reviewer and then goes on by itself. The panel says who is back first, and when. It had the author look at its work once more, and then the story went to "On hold" although there was nothing for you to do. Your choices on the Agents page still end the wait at once.
- When a run begins again, such as after an update, what had passed its checks is merged before an agent begins with anything else.
- A story whose review is all that it misses goes straight to the review when the run begins again, also after an update. An agent had to look at it first, only to say that it is done.
- While agents wait for you and you say nothing, a nonstop run that goes step by step tries again after 30 minutes, then after 1 hour, and then every 2 hours. It was every 30 minutes. Your answer or a message still ends the rest at once.
- An approved story does not go back to an agent and to a second review because another one added to the same notes, or to the list of decisions. Overseer puts both together and runs the checks again. Only a real clash needs an agent, such as the same sentence in two ways. [How they are delivered](docs/stories.md#how-they-are-delivered)
- When an agent has to bring two stories together, it does so while the first one is in its checks, and not after them. With more than one agent at the same time it has a worktree of its own for that, so what is built already goes on to its checks and is merged meanwhile. It waited until that agent was done. One that usually takes more than twice as long as the quickest gets such a turn only when nobody else can, because the other stories wait for it.
- When an approved story had to be brought together with another one, the next reviewer is told what was approved, and judges what is new since. It got the whole story again as if nobody had seen it, and sent work back that others had approved. Something older sends it back only when it is critical. [How they are delivered](docs/stories.md#how-they-are-delivered)
- Agents are asked to give each story a line of its own in your guide, and to leave the lines about other work as they are.
- An agent that builds a story reads what was said about that story, and what you typed lately. It read the last twelve turns, whatever they were about, which was half of its prompt.
- In a repository without CI, a pull request waits 5 seconds to see that there is none, and not a minute. Only the first one of a run waits longer.
- When the work changes what people see, the reviewer looks at its pictures before the code, all of a picture before its parts, and sends back what is covered, what cannot be told apart and what belongs to nothing. Stories about such a change also say what somebody who sees it for the first time has to understand.
- When the program of an agent ends without an answer, another agent takes the turn over at once, and the one that failed goes last for 10 minutes. After 2 failures in a row the run ended, even when the others were well. [When something breaks](docs/stories.md#when-something-breaks)
- When a hook of your repository does not let a commit through, an agent gets what it said and fixes it. The run ended there.
- You choose which of your own Claude Code plugins go along into a project, and whether the services of your Claude account do, such as Gmail: on the page of Claude, under "Skills". Each session is shorter without them, so your limits last longer. [What Claude brings from your account](docs/configuration.md#what-claude-brings-from-your-account)
- OpenCode works with GLM-5.3 until you choose another model, and not with GLM-5.4. Its plan Go gives about 13 times as much of it. A model that you chose stays.
- What needs you is done where you see it. A story that could not be finished has "Try again" in its row of the overview, one that is yours to merge has its pull request there, and both say why they wait. The window of the story has the same.
- When you answer a question and another one waits, it opens in the same window. A second tap on the answer before does not count for it.
- Overseer is tested on Linux too. The whole test suite passes on Ubuntu 24.04 with every Python from 3.10 to 3.15.
- Overseer is a little quicker before and after each turn of an agent. It starts git about a third less often there, because it no longer asks again what cannot have changed.

### Fixed

- The app no longer says that the panel does not answer when you come back to it. A phone that wakes up has no network for a few seconds, and the first question that failed took the page away. What was there stays now, a page that has just opened shows the eye of Overseer looking for your computer, and only after 8 seconds without an answer it says that nobody answers.
- With several agents at the same time, a story goes on with your answer while another agent plans the next epic. It waited until that plan was there, which can take a quarter of an hour, and everything that needed the story waited with it. A run with nothing left to plan no longer ends either while a story is built that you added meanwhile. [Several agents at the same time](docs/stories.md#how-they-are-delivered)
- What Codex does on the web has a name in the panel: what it looked for, or the page that it opened. Each of these steps was only "Searching web:", with nothing after it. The terminal says "Searching the web", because Codex tells the rest only once the step is over.
- On the overview, the day when an agent is back no longer covers its name. A day that is far off is there without the time, which its page has.
- An agent gets nothing of the Claude Code session that Overseer was started in. It could take itself for a part of that session, and had what is needed to write to it.
- What a review or a stopped turn left running in the background ends with it. A program that compares two versions, for example, went on after its review was given up, and took a core of the computer from the checks. A service with a session of its own, such as a database, stays. [The time of a turn](docs/configuration.md#the-time-of-a-turn)
- An update of the panel or of a run ends what it is just asking a CLI for, such as what the plan of Devin has left. That program stayed open without end, and could take a core of the computer.
- An update takes the runs along every time. When the panel changed to the new version at an unlucky moment, its run stayed with the older one, and the card asked you to update once more.
- With more agents at the same time, what an agent built goes on in every worktree. When three others had work in them that was not finished yet, such as that of a story that waits, the fourth agent stood still after its turn, without end, and a pause or an update waited for it too. The panel now also says so when nothing goes on for 30 minutes after a turn.
- With more agents at the same time, a run goes on when git stumbles over the copy of a check that is deleted at that moment. The run ended there with "The branch was not changed: fatal: Invalid path", although nothing was wrong.
- When the last copy of a check is deleted while git looks at it, Overseer asks git again, as it did for the others. It took that for an error.
- What Overseer itself merges into the branch of a story is nobody's work. With more agents at the same time it counted as the work of those that were at something else then, and as long as they were, they could not review that story. The run also said that "a turn began in another worktree, and that turn has not ended", and the push called it "commits that no agent made".
- A story that waited for you keeps its title when it is merged. The commit with what it had until then was called "WIP: …", and when nothing or little was added later, that was the title on your main branch.
- When the model of Devin ends its turn without an answer, it is asked once to go on, with all that it knows of the work. Another agent took over, and began with reading. When that does not help either, the notice says what Devin said, and not only "provider exited with code 1".
- "The review sent this work back 3 times in a row" is about the story that is worked on now. With more agents at the same time it counted the reviews of the story before.
- An agent that fixes failed checks can read all that they said. The copy that they ran in stays until the story is checked again, with the logs and pictures that they wrote into it, and all that they printed is in a file beside it. The agent got only the last lines, and everything else was deleted, so it had to run the checks again to see what failed.
- A file that is not committed, and that the branch of a story has too, no longer ends the run. When both are the same, such as one that a tool of an agent wrote into the wrong folder, the run goes on. When they differ, only that story waits for you, and it names the file.
- When a run ends or pauses while other agents work, such as for an update, each one ends its turn, however long that takes. After 30 minutes it was stopped, and its turn was lost.
- When a run ends by itself while other agents work, you get the alert, with the reason. It came out as "Paused, as you asked", so no alert was sent.
- An answer counts as soon as it is complete. When an agent had left a command running, its program could stay open after the answer, and Overseer waited for it until the time of the turn was over. Then it threw the answer away and gave the turn to another agent. Now it waits one minute, ends the program and what it left running, and goes on with the answer. [The time of a turn](docs/configuration.md#the-time-of-a-turn)
- A pause ends the run once the agents are through, also when a story passed its checks meanwhile. With more agents at the same time, the run could stay at "Pausing" without end, keep a core of the computer busy, and not hear Stop either. An update waits for a pause, so it was stuck too. That story is merged first when the run begins again.
- The forecast of when an agent reaches its limit does not start over because of an older reading of its quota. Each copy of a project keeps its own for some minutes, and one that was behind looked as if quota had been given back.
- A story that is done stays in the line when GitHub or the network does not answer, and is merged once it does. One failed answer could leave it to you to merge, and 5 minutes without one set it aside. The run tells you when that takes long.
- When something else was merged at the same moment, Overseer tries the merge again. If that left a conflict, an agent resolves it. The pull request waited for you.
- Two built stories do not stop a run when one of them waits for a story that has to go first. With more agents at the same time, nobody was given that one: the run went from one branch to the other about once a second, without end, and a question that is only on one of them came and went in the panel. A run that finds nothing new now also waits a moment before it looks again.
- The wait for quota names who is out of it when another agent has some and you chose that it does not build. It said "Everyone is out of quota".
- With more agents at the same time, each has the settings that the run began with. It read them from the branch that was checked out at that moment, so an older limit there could leave an agent waiting for quota that it had.
- Three questions in a row do not make a nonstop run rest. Only stories that could not be finished do.
- A plan that could not be made does not end a nonstop run. It tries again after a rest, or as soon as you change something in the plan.
- When a run ends because of failures, it names the last one, and not only how many there were.
- An agent with its own copy of the project does not begin a story where the work of another one is not committed yet.
- A decision that a finished story leaves for you stays in the panel, with its pictures, and takes your answer whatever branch the checkout is on. It could vanish while you looked at it, with "that decision is gone".
- Stories that turn out to need no change are done at once. Two of them could keep every agent idle until the checks of another story were over.
- An epic is written out while the checks run. The run waited for them first, and no story began meanwhile.
- An agent that fixes what a review found gets the whole story, with your answer and when it is done. A long story was cut before that.
- A question that another story left for you is not taken for one of the story that is built now. That one could stop and wait for your answer to it.
- On a phone, "Show less" is below the last story of a column. It was on top of it.
- A story whose fix waits for quota does not go to "On hold" when the run ends meanwhile, such as with an update. It said that the story needs you, although there was nothing for you to do. The agent that is back first gets what the review or the checks found.
- A story that waits for you takes no more turns until something new comes. When its question got lost, agents could begin it again and again, only to say that they wait: 37 turns in half an hour in one case. Now an agent looks once more at most. After that the question stays with the story, with its choices, until you answer.
- A story that waited for the choice in another one asks you itself when that choice was not enough. It could begin again and stop for the same until the other one was merged.
- The overview does not warn that the list of decisions is not valid while an agent is at work in it, such as when it resolves a conflict there.
- When only stories that wait for you are left, the run says so once. It said it twice.
- Turns that only say that they wait for you do not count in what a build of an agent usually takes. They made a build look cheaper than it is.
- Turns of the same account that run at the same time share what was used in that time. Each one counted all of it, so with two stories at once a build looked almost twice as expensive as it is.
- When every agent is at its limit, the run goes on seconds after the first limit starts again. It could take up to 10 minutes to see it.
- With more agents at the same time, a story that asks you something shows its choices, and waits for your answer. Where the decisions of the project are kept in git, the panel showed the question without them, and after a few minutes an agent went on with the story without your answer.
- With more agents at the same time, a question that you answer while an agent still works is not asked again. That agent did not see your answer, and its story waited for one more. A question that a story asks also comes with its choices from the beginning: for a moment the panel showed it without them, which could be a second alert. And it is there once, also while the agent leaves its branch.
- With more agents at the same time, a message goes to the story that its agent was working on when you sent it. Whichever story ended its step first got it, so an agent could change another story with it. And "Interrupt now" stops the agent that you wrote to, also while the run has another one that plans: it stopped that one. [Steer](docs/panel.md#steer)
- When you choose more agents at the same time, the next one begins at once. It waited until the story that was being built was done.
- While the run has a story itself, such as one that goes back to an agent because of a conflict, an agent that ends its own story gets the next one. It had nothing to do until then.
- A comment or a new text has a story that could not be finished tried again. The docs said so, but it stayed on hold.
- When agents that build next to each other all wait, such as for quota, the overview says so, until when, and offers "Try now". It looked like a run that works. The time is that of the first agent that can build again, and a login, a new plan or a free reset ends the wait at once.
- The page that says that the panel does not answer, and a few short notices, showed the quote marks around a command instead of the command as code.

## [0.17.0] - 2026-12-27

A quieter panel, a live conversation with each agent, and several agents that build at the same time while the checks run elsewhere. OpenCode joins Claude, Codex and Antigravity.

### Added

- A first use with three questions, in a project where Overseer never ran: who works there, with what each agent still needs, how your tests are run, and what comes first. It finds the command of your tests, tries it when you ask, and keeps it in `overseer.json`. After the first story it shows who did what and what you can do next. [The first use](docs/panel.md#the-first-use)
- OpenCode, as a fourth agent, with the models of the plan OpenCode Go. It appears by itself when it is installed and logged in, with its limits of 5 hours, week and month. At first it only reviews: turn on "Writes" for it on the Agents page when you trust its model with that. You choose the model and the effort of each role on its page. What you wrote for Claude Code is kept from it, and the free models, which may be trained with your code, are left out. [OpenCode](docs/configuration.md#opencode)
- A live conversation with each agent. Its page shows what it says and does as it happens, after its last turns in short, with a field for your message below. Claude and Codex read a message while they work, as soon as the command that they are in ends, answer it there, and go on. Antigravity reads it when its step ends.
- Each message says where it is, in the conversation and on the Activity page: it waits, an agent has it, or it has an answer. The agent answers in a few sentences what it does about it, and you can open all that it did.
- You can edit a message, or take it back, until an agent has it. In the terminal: `/queue edit <number> <text>` and `/queue remove <number>`.
- An alert when an agent answers a message or a comment of yours and you are not at the panel.
- Comments on stories. You write one in the window of the story: an agent that works on it reads it at once, and otherwise the one that builds it reads it first. It answers what it did about it. A story is not merged while a comment of yours is unread, and one that waits for your merge goes back to an agent when you comment. In the terminal: `/stories comment <number> <text>`.
- What a reviewer sends back is in the story, one problem after the other in plain words, each with what the author did about it: fixed, or not changed and why. The next reviewer gets those reasons.
- An agent that finds out something that another story needs leaves a note on that story, for whoever builds it.
- A card on the board shows how many comments its story has.
- The checks of a story can run in a copy of the project while the agents go on: one reviews the story, and the next one is built. Nothing gets a pull request before its checks pass and it is approved. When they fail, an agent gets what they said. The first time, the agents wait until the checks passed in the copy once, and if they only pass in the project they go on there. [In a copy](docs/stories.md#how-they-are-delivered)
- The checks in a copy can run on another computer of yours, so that this one stays free for the agents. You add it on the Settings page, with a name and what you type after `ssh`, and "Checks on" in the run settings moves them from one to the other, also while they run. When that computer does not answer, they run here at once. In the terminal: `/stories computer <name>`. [On another computer](docs/stories.md#how-they-are-delivered).
- Two or three agents can build at the same time, each a story of its own in a worktree of its own, and have it reviewed. Overseer puts what they built together, has it checked, and merges it one after the other, while they go on with the next stories. The overview, the board and the terminal show what each one does, and a message reaches the one you mean. It is "Agents at the same time", where you start a run and in its settings while it goes on, and in the terminal `/stories agents 2`. It takes a nonstop run with pull requests that Overseer merges, and checks in a copy or in CI. [Several agents](docs/stories.md#how-they-are-delivered)
- "All", next to the names in that switch, has all of your computers check stories at the same time, one story on each. When only one waits, the quickest computer that is free takes it. In the terminal: `/stories computer all`.
- You choose where the checks of a pull request run: in the project, as until now, in a copy, or only in CI. Only in CI the agents don't wait either, but a mistake shows up later, and each fix runs your CI again. It is on the Settings page, and in the terminal: `/stories checks copy`. Without CI for pull requests the checks run on this computer all the same.
- Links on the overview, next to the repository: the project's file in Figma, its board, any web address. You add, rename and remove them under "Pages and links" on the Settings page. Pages of the project can have another name there too.

### Changed

- A new layout for the panel, with a quarter of the words and less than half of the buttons on the first page. It shows what needs you first, then what is under way, what was merged today, and how much of its 5 hours and of its week each agent has used. The Overview, Plan, Agents, Connections and Settings pages are on the left on a computer, and at the bottom on a phone. [The pages](docs/panel.md#the-pages)
- What you change while a run goes on is in its "Run settings", what you choose once is on the Settings page, and who writes and who reviews is on the Agents page. All that happened, with your messages, is on the Activity page.
- An empty column of the board is always folded, also one that you had opened before, and opens by itself when a story comes. On a phone and in a narrow window columns fold too.
- The playful look keeps its characters and colors. Its night scene is gone.
- Each agent gets a part of the builds and of the reviews, as large as the room that it has for them. Until now all of them went to the one with the most room, so another one with nearly all of its quota left could go without work for days. [Which agent gets the turn](docs/how-it-works.md#which-agent-gets-the-turn)
- While the checks or CI run, an agent is "Waiting" and not "Ready", and its card says for what.
- A nonstop run with pull requests goes on building while CI runs, instead of waiting. CI can have up to four stories at the same time, and the next one is built meanwhile, also while one that is built waits for room there. They are still merged in their order, and the second one needs no other run of CI when the first one is merged as it was. If CI fails, or you comment on a story in CI, an agent goes back to that one. The overview, the board and `/stories` show all of them.
- The overview has a row for each story under way, with who works on it and how far it is, instead of one row of steps for all of them. The one that is merged next is at the top.
- A project without CI for pull requests has no step "CI" any more: not on the overview, on the board or in the terminal.
- A clip that a phone cannot play, or that is too heavy for one away from home, plays there as a light copy. The panel makes it when `ffmpeg` is on the computer, and the clip itself stays as it is. "Play the original" is next to it.
- What you add or answer while the run waits for CI is built at once.
- Answers that only have to be recorded, such as "All is well", go together in one change and one pull request, instead of a story, a review and a run of CI for each.
- The page of an agent has a small header, and room for the conversation. The numbers of a turn and the files that it edited are under "Commands", and "Retire" is under "Roles and effort".
- In the terminal too, what you type while Claude or Codex works is read during its turn. `/steer` still stops it at once.
- A reviewer is told what you said to the author of the work while it was done, so that it does not send back what you asked for.
- When a run is stopped, the messages that nobody got stay in the list as not answered, and "Send again" puts one back.
- The terminal says what a command of an agent does in the same words as the panel: `Reading a.py and b.py`, `Searching for login`, `Looking at what changed`.

### Fixed

- A question could come back after you answered it, when the agent that asked was still working and changed what it was about, such as a drawing. The panel shows a question once the turn that asks it has ended.
- Two stories could ask you for the same choice, when one was planned after the other. The later one waits for the first now, and goes on with what you chose there.
- An epic whose stories are all done, with an idea of an agent left, looked as if it waited for a decision of yours. It says "Built, 1 idea left" now, and its page says that adding or dismissing the idea closes it.
- A phone that slept or changed networks could go on showing the panel as it was before, with stories that were merged long ago still in CI. The page asks again as soon as you come back to it, and says so when the panel does not answer.
- A story that is merged says so on its card and in its window, with the sign of a merge. Until now it had the sign of an open pull request.
- A clip that is only there to watch, and not to choose, did not open when you pressed it.
- A message that waited was lost when the run ended, or began again with a new version. It stays for the next run now.
- A message was lost when nobody could work in the step that took it, or when the agent failed in it. The next step gets it.
- A pull request that was merged just when the run ended is seen as merged by the next run, and not opened again.
- The text of a red notice was hard to read in the light colors.
- The page stood still for up to a minute when an agent ran a command with a very long word in it, such as a line of thousands of dashes.
- A script that an agent ran in a virtual environment, or with a flag of Python, has its name in the list of commands, and `make test` is no longer called a build.

## [0.16.0] - 2026-12-26

A run can go story by story: it divides an epic into stories, builds one after the other, and delivers each one, up to a pull request that is merged when CI passes.

### Added

- "Story by story", next to "Step by step", when you start a run. An agent divides the next epic into stories, and they are built one at a time. A normal run ends after one story. A nonstop run builds all of them, divides the next epic, and goes on. In the terminal: `overseer continue --stories`, with `--always` for nonstop.
- Epics: the larger results that you want, built one at a time in the order that you choose. The phases of your guide become epics by themselves, and you add, edit, move and take out your own. In the terminal: `/stories epics`.
- An epic says all that there will be, without code: why it comes now, each part of it and how it behaves, what is decided and what is still open, what is not in it, and when it is done. An agent writes it out from your guide and your documents, always for the epic that is being built and the next four, so you can read and edit them long before their turn. The stories are made from that text alone, and only the agents that build a story read the code. You can have one that is further away written out too. In the terminal: `/stories epic write <number>`.
- The page of an epic has that text, with a tick for what is true already. Next to it are how much is done, its stories, who built and reviewed them, what you decided, and what happened when.
- The Plan page: the stories on a board with Backlog, Planned, To do, Working, On hold and Done. What needs you is on hold with its question, and the others go on. A story opens with what it asks for and, at its side, where it stands. `/stories` and `overseer stories` show the same columns in the terminal. A column shows the cards that fit on the screen, and "Show more" opens the rest.
- Each story has a description and a list of what has to be true when it is done. You can read all of it, and edit it until an agent begins with it.
- You approve a plan, change it, or ask for another one before it is built. A nonstop run begins without asking only when the epic is yours or comes from your guide.
- You add stories of your own, to any epic or to none, also while a run goes on, and make stories of the ideas that the agents leave. An idea says what is there today, what to do and why, and stays until you add or dismiss it.
- An epic is done when its stories are done and nothing that came up in it, such as a bug or an idea, is left to decide. Meanwhile the run goes on with the next epic.
- A run of stories needs a guide, an epic or a story. Without any of them the panel asks what should be built, instead of letting an agent guess.
- An idea that belongs to a story that nobody has begun says so, and becomes a task of that story when you add it. You can also choose another story, or make it one of its own. If the story was begun meanwhile, it is one of its own. In the terminal: `/stories take <number> [story]`.
- A story goes straight to the branch, or gets a pull request of its own through the GitHub CLI. Overseer waits for CI, has an agent fix what fails, and merges it if you choose that. It merges only the approved commit, after CI passed.
- A story in To do that an agent has begun already, such as one that asked you something and has its answer, says "Started".
- A story that needs you is set aside with the reason, or with a question and the answers to choose from, and the run goes on with the others. The page, the terminal and the alerts tell you. The window of the story has the whole question: what it made on its branch and asks about, the answers, and a field for your own words.
- An answer that no story waits for becomes a story of its own.
- A story that waited gets what was merged meanwhile, and an agent resolves the conflicts before the pull request is opened.
- A newer version shows up in the corner of the page, on the computer and on the phone, with what is new in it. One press updates Overseer and brings the page back, and a run that goes on nonstop comes along after its step.
- The panel opens pages of the project, such as a gallery that the agents build or a coverage report, on the computer and on the phone. They are at the top of the overview, and always show the file as it is now.
- A button at the top of the overview opens the repository on GitHub, GitLab or wherever its remote is.
- Connections, a page next to the plan: what the agents reach through MCP, such as Figma or Linear, in one place for the three of them. You connect a service by its address or its command, log in from there, and take it out again. What one of them already has from a plugin or its account goes to the others with one press. Each agent keeps its own list and its own login in its own CLI, of the account that it uses in this project. In the terminal: `/connections` and `overseer connections`.
- Decisions and answers show video clips too, next to images and sounds. Each one has a picture from inside it, its length, and whether it has sound. It plays at once, and from it you go to the clips of the other answers and choose.

### Changed

- One scale for the whole page, in both looks: letters, spaces, corners, buttons and fields have the sizes that Radix Themes uses. Text and the borders of fields stand out enough from what is behind them, also in the light, and everything you press is large enough for a finger.
- Each sign means one thing. A commit, a pull request, a merge, CI, a review, a story, an idea, the plan and a connection have their own, and what removes something is a bin, no longer the cross that closes a window.
- The team is a list with one row for each agent. What happened is next to what goes on now, windows with a form are narrower, and a long list opens with the same sign everywhere.
- What an agent says keeps its paragraphs and lists on its Story page.
- On a wide screen the pages are in the middle, and the epics to come are beside those in progress.
- No notifications while you use the panel, on any device: what needs you is on the page already.
- The name of an option is shown only when it is a letter or a number. Before, one could read "keep. Keep it".
- On a phone, the answers of a question come after its pictures and do not cover them.
- The option that an agent recommends is green, without the word next to it. Options with a picture are side by side.
- The link to everything that an agent did in its turn says "See all it did".
- On a phone, the overview is shorter: one row of buttons, one row of steps, and what needs you comes first.
- Links have the color of the text around them, and those that leave the panel say so.
- What has the focus is outlined without covering what is around it. A field lights its own border.
- An agent that builds has the sign of code, not a pencil, and on the overview it stands next to the name of its job. What the agent runs has room of its own under the character.
- Commands, folders, the descriptions of skills and what an agent says are whole. Before, dots took the place of the end.
- The names of new files, and what a story comes after, are shown whole.

### Fixed

- The commits to review, the changed files and the new assets on the overview are those of the branch that is checked out. Before, what waited on other branches was counted too.
- A stop or a pause in the first second of a run was lost, and the run went on.
- After an update, a page that the browser had kept could stay on the old version.
- An answer that was pressed twice in the panel was sent twice.
- Notifications about a question came twice, or after you had answered it. Each question comes once, and a phone that wakes up late hears how things are by then. The window of the alerts shows how long the last one took to arrive.
- A question that you had answered came back when its story went on.

## [0.15.0] - 2026-12-25

The terminal tells as much as the panel, in the same words.

### Added

- A session opens with what was done while you were away, and with the decisions that wait for you.
- `/recap`, and `overseer recap` from the shell, tell what was done in the words of the agents, each with its commits.
- The bars of the quotas have the mark of even use, how much is in reserve or in deficit, and when the agent reaches its limit at this pace. Beside them is who builds and who reviews next, who only reviews, and who rests.
- `/reset` shows the free resets of Codex, and `/reset codex` uses the one that expires first. From the shell: `overseer reset`.
- While an agent works, the last line tells where the step is: writing, checks, review or push. What you type has a line of its own below it.
- A run ends with a summary: the steps, the commits, whether all of them are approved and pushed, and who did what.
- When the checks fail, the end of what they printed is shown.

### Changed

- The terminal uses plain words: "Codex is reviewing Claude's work" in place of "starting review (cross-review) with codex (implementer: claude)". A script that reads this text has to be changed. The output of `--json` is the same.
- The line at the top of a turn tells why this agent got it.
- While everyone is out of quota, the run says it once, with who comes back first. It said it again every 10 minutes.
- The prompt is `›`. Who works next is in the list of the agents.
- In the panel, an agent at its limit does not repeat when it comes back: the bar of that quota tells it.

### Fixed

- The answer of Codex was shown twice in the terminal: as something said on the way, and as the answer.
- While Overseer waits for quota, what you type has its own line too.

## [0.14.2] - 2026-12-25

The work goes to the agent that can afford it, and a free reset of Codex does not expire because you forgot it.

### Added

- The bar of each quota has a mark where even use would be by now: green while the agent has quota in reserve, red when it is in deficit. The line below it tells how much.
- When Codex has free resets of its quota, the panel shows how many and until when, and its page has a button that uses one. `overseer quotas` tells it too.
- A free reset that is about to expire is used in its last half hour, if Codex is at a limit or near it. The page and an alert tell you. A switch on the page of Codex turns this off, for every project that uses the account.
- When Claude or Antigravity is out of quota, its page tells where to use a free reset of theirs: only you can.
- "Roles and effort" tells what a build and a review of the agent take from its quota on average.

### Changed

- Overseer measures what a build and a review take from each quota, and gives the turn to the agent with room for the most of them. Before, it went by the percentage that was left, although one build may take 3% of the 5 hours of one agent and more than half of those of another.
- An agent with less left than one of its builds takes only reviews, until its quota begins again. It still builds when nobody else can. Your choices in the Team card stay as they are.
- A time in the next 12 hours is told without its day, also past midnight.

## [0.14.1] - 2026-12-25

An agent goes back to work when its provider renews the quota early.

### Fixed

- Codex and Claude stayed out of the turns until the reset that they had announced, also when the provider gave the quota back before. Overseer only knew what they told in their last turn, and without quota they got no other. Now it asks their CLIs, at most every 5 minutes while the quota is out, without using any of it.

## [0.14.0] - 2026-12-25

The panel has two looks: a sober one, which is the new default, and the playful one from before.

### Added

- The palette at the top of the panel changes its look, for each browser. **Pro** has sober colors, and shows each agent with one mark that tells its job, or why it does not work. **Playful** is the look from before.

### Changed

- The panel opens in the Pro look, also after an update. To go back, choose Playful.
- Five roles have plainer names in the panel: senior builder, fix reviewer, final reviewer, visual reviewer and investigator. They do the same as before.

### Fixed

- In the playful look, the small icons show the whole mascot, in the middle and at the same scale for every agent, with its hat and tool. They were cut at the legs, and the tile behind Claude looked like hair.

## [0.13.0] - 2026-12-25

The mascots look like the tools they stand for, and a test alert says whether it arrived.

### Added

- After a test, the window of the alerts says whether this device got it. When it did not, a button sets the alerts up again.

### Changed

- New mascots, drawn after the real ones: the small square crab of Claude Code, a cloud with a prompt for a face for Codex, and a rainbow arch for Antigravity. The colors of Codex and Antigravity follow, in the panel and in the terminal: Codex is blue and Antigravity is green.

### Fixed

- Alerts could be on and never arrive. The push service of the browser also takes messages for a device that it no longer wakes, and the panel said "Sent" all the same.

## [0.12.0] - 2026-12-25

The panel tells everything that was done while you were away, and alerts work on more phones.

### Changed

- "While you were away" tells everything that was done, in the agents' own words and with nothing cut: every commit, why a review sent something back, and the decisions that wait. It stays until you close it, also when the page reloads.
- Turning alerts on sends the first one, so that you see that they work.
- The README is short and shows the terminal, the panel and the phone. The details moved to pages of their own in `docs/`.
- On a phone, the top of the page has one Overseer icon instead of two, and the projects and the alerts are always in sight. Overview has an icon of its own.

### Fixed

- Alerts work with the push service of any browser. Before, a phone with a service that was not on a short list got "this browser uses a push service that Overseer does not know". An address in your own network is still refused.
- Alerts could seem to do nothing. The browser may take a minute to answer the first time, and the page did not say so: closing it left them off. It now shows that it is working on it, goes on when you come back, and says what went wrong.
- The panel forgot a device that turned alerts on when the push service did not know it yet, a few seconds after.
- A message that waits for the next step is shown whole, and so is what each agent is up to.

## [0.11.0] - 2026-12-25

The panel says whose account each agent uses.

### Added

- The panel shows the email address of the account that each agent uses in the project, so that two accounts of the same CLI are not taken for each other.

### Fixed

- On macOS, Claude was logged out in a project whose `config_dir` was `~/.claude`, its default directory. It now uses the default account.

## [0.10.0] - 2026-12-25

The panel says when an agent needs you to log in, and keeps itself up to date.

### Added

- An agent whose login ran out shows as logged out, with the command that logs in to the right account and a button for when you did. You get an alert, too.
- A panel that stays open, such as the app on a phone, takes a new version of Overseer by itself. It keeps what you typed, and waits while a window is open, something plays, or you type.

### Changed

- The time when a quota runs out stays on the page between turns, also when the last reading is old. The page still says that it may be out of date.

### Fixed

- When nobody could work because of a login, a nonstop run said that everyone was out of quota and that there was nothing to do. It says who has to log in, and "Retry now" tries at once, also in the first minute.

## [0.9.0] - 2026-12-25

A nonstop run works past the decisions that wait for you, and the panel tells when a quota runs out.

### Added

- The panel says when an agent reaches its 5h or weekly limit if it goes on as lately, or that the quota lasts until the reset.

### Changed

- With "Run nonstop" (`overseer continue --always`) a decision that waits for you no longer stops the work. Agents leave it open and take other work that does not depend on it, also when the plan puts that work later. The loop rests only when everything left needs you.

### Fixed

- An answer that you give while an agent works is used at once, and not after the 30 minutes of rest.
- Claude's quota no longer goes down when a status line shows an old number again after a turn.

## [0.8.0] - 2026-12-25

The panel tells you when it needs you, shows what a decision is about, and starts from the guide of the project.

### Added

- Alerts on a phone or a computer, with the page closed: a decision waits, a run ended without you, or a run looks stuck. They go through the push service of the browser as an empty message, and the device gets the text from your own panel.
- Pending decisions show their pictures and sounds, with the versions side by side. You can enlarge them, listen, choose a version of each piece, and answer. Agents add them with `media` in `decisions.json`, and are told how.
- An answer that no agent has read yet can be taken back.
- The Start card shows the guide of the project and its next tasks. A goal is optional, and can be kept for every run. Without a guide, a button asks an agent to write one.
- "What changed" has the last commits with the changes of each file, and images before and after. "While you were away" sums up what was done since your last look.
- The panel says why an agent was chosen, and shows a sign when a run looks stuck, with what you can do.

### Changed

- Without `state_file`, Overseer looks for a guide with a usual name, such as `PLAN.md`, `TODO.md` or `docs/project-state.md`, and says which it follows. Each turn gets its beginning. Until now a turn got none.
- `overseer continue` without a goal uses the goal that you kept in the panel, if there is one.
- While the checks run, the panel says that no agent works and that nothing waits for you, and how long they took before.
- Claude's quota comes from what Claude Code reports during its turns too, not only from `usage.json`. The newer one counts.

## [0.7.0] - 2026-12-25

A panel in the browser: see what each agent does, talk to it, and choose its model and effort.

### Added

- `overseer panel` opens a local page with every repository where Overseer ran. The overview has the quotas, the agent that works and its role, the current command, the last turns, new assets, and the pending decisions. Each agent has a page with a summary in plain words, its commands, assets, answers, skills and instructions.
- The panel lists your projects and opens each in its own tab, starts the loop in any of them, and follows several at once. Its address stays the same, and `--also-at` accepts the name of a private network, for a phone.
- The panel can be installed as an app, with its own icon and window, on a computer and on Android.
- In the panel you can pause and stop the loop, answer decisions, interrupt an agent, leave a message for the agent and role that you choose, and start a single turn when nothing runs.
- The Team card chooses which agents build and which review in a repository, down to one agent for everything, and turns cross-review on or off, also while the loop runs. It goes before `cross_review` in `overseer.json`, and `--no-review` goes before it. The terminal says so when a choice holds.
- An agent whose plan ended is out until it is back, in every repository with the same account: you say so in the panel, or its own CLI does. It gets no turns, reviews, messages or settings, and the panel shows its grave.
- `overseer continue --always`, the "Run nonstop" switch of the panel, and `/always` keep the loop going: it waits when nobody has quota, begins again after a pause, and ends when nothing is left to do or you stop it.
- Model and effort can be set per agent and role in the panel. The choice applies from the next turn. The `OVERSEER_*_MODEL` and `OVERSEER_*_EFFORT` variables still win.

### Changed

- The log of a turn of Claude Code in `.overseer/runs` now has each command in full, its time, and whether it worked.
- A Mac no longer goes to sleep while the loop runs. Its screen still may.
- Overseer keeps `.overseer/live.json` while it runs, and the choices you make in the panel in `~/.local/state/overseer`.

### Fixed

- When nobody has quota, the time of the next reset waits for every limit of an agent. After a rate limit it could name the end of the pause, with the 5h window still full.

### Known limits

- An Overseer of an older version that is still running can be watched in the panel, but takes no messages, pauses or choices from it.

## [0.6.0] - 2026-12-25

The loop goes on with whatever providers are left, down to one, and has no step limit.

### Before you upgrade

- **A provider may now review its own work without you turning anything on.** It happens only when no provider that wrote none of the work has quota. Until now the loop paused there.
- **`overseer continue` no longer stops after a fixed number of steps.** Pass `--max-steps` if you want a limit.

### Changed

- When only authors of the work are left, one of them reviews it in a new, read-only session, and an approved commit goes up. The one that wrote last is chosen only when no other can. Overseer decides again at each review, and says when the reviewer wrote the work.
- `overseer doctor` warns that reviews are weaker when only one provider is ready.

### Removed

- `--solo` and `/solo`. What they did now happens by itself when it is needed. To keep to one provider, disable the others in `overseer.json`.

### Known limits

- A review by a provider that wrote the work is weaker than a cross-review: a model tends to miss its own mistakes. What was approved this way is not reviewed again later.

## [0.5.0] - 2026-12-23

Solo mode: one provider may do all the work and review it, when you say so.

### Added

- `/solo <provider>` at the prompt, or `--solo <provider>` in the shell, lets only that provider work. A new, read-only session of it reviews what it wrote, and an approved commit goes up as after a cross-review. Overseer says when a provider reviews its own work, and when that is all the review a commit had. No other provider takes over when it hits a limit: the turn pauses.
- Solo mode lasts until `/solo off`, `/new`, or the end of that Overseer. It is written to no file, so neither `overseer.json` nor an agent can turn it on. `/solo` alone and `/status` show whether it is on.

### Changed

- Without solo mode nothing changes in who reviews. When the loop pauses because nobody else can review, it now also says how to turn solo mode on, and so does `overseer doctor` when only one provider is ready.

### Known limits

- A review by the provider that wrote the work is weaker than a cross-review: a model tends to miss its own mistakes.
- What another provider rejected in an earlier run is reviewed again by the one that works alone, which is not told what was found then.

## [0.4.0] - 2026-12-23

The gate recognises rejected work by what it changes, in every worktree, and asks before it commits a file that you changed too.

### Before you upgrade

- **The loop pauses on a file that both you and an agent changed.** It used to commit the file whole, with a warning. Now nothing is committed until you take your edits out, or run the loop again to let them go in. A plan that you wrote and did not commit, in which the agent marks its tasks as done, pauses it once. So does a file that you go on editing after you committed the agent's version of it with changes of your own.
- **What you commit yourself of an agent's work is reviewed too,** when nobody approved that work yet. The next loop on that branch covers your commit, which used to go up with the next approved push.

### Added

- What was rejected in one worktree of a repository is reviewed when it comes to another. When a worktree is removed, what was waiting there is taken over by the next loop in another one. That includes what an agent committed there in a turn that has not ended, or that was cut short when Overseer was killed.
- When Overseer was killed (`kill -9`) and its agent went on working, the next run stops the agent, with what it started.
- After a plain prompt that changed files, Overseer says that they are not committed, and which command goes on from there. A prompt of one word that is almost a command, such as `continuar`, goes to the agent with a hint, and `overseer cotas` asks whether you meant `quotas`.

### Changed

- What the verify command or a Git hook changes in the files of the agents, as a formatter does, is recorded as such. When an agent changes one of those files again, the commit that takes it says so, and the loop does not pause.

### Fixed

- While Claude Code worked, Overseer showed only `thinking...` and a clock, because the CLI prints nothing in its text format until it is done. It is now run with `--output-format stream-json`, and each file that it reads or edits, each command and each remark is shown as it happens, as with the other agents.
- A rejected commit that was squashed, amended with `--reset-author`, committed anew, or taken only in part on another branch counted as your own and could be pushed without a review. Overseer now recognises it by its files too, even when Git no longer has the first commit.
- An agent that you plugged in had another color in each place, and at the prompt and while it worked those of Antigravity and the icon of Codex. It now has its own everywhere.
- After you amended a rejected commit and the result was approved, the version that had been rejected could come back, whole or file by file, and be pushed without a review. So could a second commit that an agent made in the same second as an approved one.
- What an agent committed in a worktree that it made during its turn, and left there, could be pushed without a review.
- A rejected change of a submodule with `ignore = all` could be pushed without a review.
- When you commit only a part of what an agent left in a file (`git add -p`), the rest is still the agent's. It used to count as yours, and stayed uncommitted.
- A rejected commit was forgotten when both `.overseer/` and `.git/overseer-gate.json` were deleted.
- A file of yours that you had not committed was committed and pushed when an agent moved it. The loop now pauses and names it.
- What you committed yourself of an agent's new file, under another name or in the place of another file, could be pushed without a review.
- What people had merged into the default branch of the remote was reviewed again on the branch it came from.

### Known limits

- On another branch, a rejected change with other content in every file, or under other file names, counts as your own.
- A rejected commit is forgotten once it is approved together with a later commit that fixes it. If you then take only the first of the two to another branch, it goes up without a review.
- What an agent commits in a worktree that was there before its turn counts as your own.
- An edit that you make while an agent works, in any file, counts as the agent's. So does a file of yours that you had not committed, when an agent gives it both another name and other content.
- What you commit yourself of an agent's work with a date from before that work, as `git rebase --committer-date-is-author-date` gives it, waits for a review only when it has a file exactly as the agent left it, or deletes one that the agent deleted.
- What you commit yourself of an agent's work waits for a review only if you run the next loop on the same branch. Uncommitted work of an agent that you put aside, with `git stash` for example, counts as yours if a loop runs before you bring it back.
- After Overseer is killed in a worktree, run the loop there once or remove the worktree. Until then, what you commit on a branch that no other worktree had checked out counts as the agent's elsewhere, and on any branch when you deleted the one of that turn.
- When two loops run at the same time, what the agent of one commits in a worktree that it made itself may count as the work of both. With only two providers, nobody is left to review it, and the loop pauses.
- An Overseer older than 0.4 does not look at what waits in other worktrees.
- Tested on macOS, with Python 3.10 to 3.15. Linux should work, but the test suite has not run there yet. Windows is not supported: use WSL.

## [0.3.1] - 2026-12-23

### Changed

- A turn no longer waits for `agy usage`, except when it was never asked for, or not in the last 10 minutes. It uses the last reading while a new one is fetched in the background, so an `agy` that hangs does not cost 20 seconds every minute. `overseer quotas` and `/quotas` still wait for the numbers of now.
- When `agy usage` fails, its last reading serves for up to 10 minutes, marked as stale.
- Overseer says when a prompt runs with a read-only role because of how it was worded, and how to change that.
- A file that an agent stopped tracking (`git rm --cached`) stays in the repository when its content also changed, or when the same step adds that content under another name, because it may have been moved. Overseer did this without a word, and now names the file.

### Fixed

- With `decisions_dir`, an answer that the agent had to apply disappeared without a word when it deleted the questions file. Overseer now tells you which one it was and what you had answered.
- An answer given while an agent worked, or changed after the agent had got it, disappeared without a word when the agent deleted the questions file. The question and the new answer now come back for the next turn. When the agent only took the question out of the file, Overseer tells you that it may not have seen your answer.
- What an agent was doing could be shown twice when its log was started again at the moment Overseer read it.

### Known limits

- Tested on macOS, with Python 3.10 to 3.15. Linux should work, but the test suite has not run there yet. Windows is not supported: use WSL.

## [0.3.0] - 2026-12-23

A full review of the program. Most of it makes the gate do what the README promises: work that was not approved does not reach the remote, and your own work stays yours.

### Before you upgrade

- **Pushes go to the branch you are on.** Before, `auto_push` sent every approved commit to `default_branch` (`main` unless configured), whatever the current branch was. `default_branch` no longer does anything and can be removed from `overseer.json`.
- **Configuration errors stop Overseer.** Invalid JSON, a repeated or unknown key, an unknown provider, a value of the wrong type, or having both `overseer.json` and `.overseer.json` now ends with exit code 2. They used to be ignored in silence.
- **A failure is a failure.** A paused or failed loop, and a refused push, exit with 1. Usage and configuration errors exit with 2, and signals with `128 + signal`.
- **The review needs an explicit verdict.** Any reply without a clear rejection used to count as approval, also when the reviewer had crashed. Now only `OVERSEER_REVIEW: APPROVED` approves.
- **Every author is left out of the review,** not only the last one. With no other provider available, the loop pauses.
- **A detached HEAD with `auto_push` pauses** instead of pushing.
- **Answering on the Pending Decisions page needs the link that Overseer prints.** Opening the bare address only shows the questions.

### Added

- A rejected commit is remembered per branch and included in the next review, also after you amend, rebase or cherry-pick it, on any branch, delete `.overseer/`, or Overseer is killed.
- An approved commit whose push failed is pushed at the start of the next `overseer continue`.
- A text of several lines, pasted at the prompt or while an agent works, is one prompt.
- `overseer help <command>`, and a hint when a command is mistyped.
- A written answer for a decision that has no options.
- Warnings when your own commits go along with a push, when a file that you also changed is committed, when a commit takes a file out of the repository that stays on disk, and when an agent file is missing.
- This changelog.

### Changed

- Automatic commits take only what the agents changed. If an agent commits files that you had left uncommitted, the loop pauses.
- When an agent switches branches, only a branch that did not exist before gets the push. Tags are not pushed.
- `/stop`, `/steer`, `Ctrl+C`, signals, and timeouts end everything the agent started, not only its own process.
- A failed login blocks a provider for one minute instead of thirty, and `/switch` to it tries again at once.
- `/switch`, `/quotas`, and the banner show the provider that will really run.
- `{plan}` comes from the goal. `{task}` does too, and comes from the agent's reply only when the goal names no task and the reply names exactly one. A goal with several tasks ("tasks 2 and 3") pauses the loop.
- A request that says not to edit, and orders no edit, runs without write access. A steer can give that access or take it away.
- `overseer doctor` and `overseer quotas` run no executable that lives inside the repository.
- `.overseer/` is readable only by you.

### Fixed

- `STATUS: BLOCKED` followed by a reason was taken for success.
- A commit hook that added files left changes staged that undid them.
- An agent's `git rm --cached`, a rename that only changes case, and a directory replaced by a link were left out of the commit, made it fail, or gave a wrong one.
- An answer could be recorded for another question after the page was out of date, or lost when an agent cleaned the files.
- Two Overseers could run in the same repository, and an old lock could block it for good.
- Quotas could be read from another account than the one that runs.
- A prompt line of 1024 characters or more could not be sent on macOS.
- Control sequences in an agent's output could change the terminal, and a link could hide its real target.

### Known limits

- After `kill -9`, the agent that was working may go on by itself. What it does after the next run starts is not recognized as its work.
- The record of rejected commits is kept per worktree.
- Tested on macOS only.

## [0.2.0] - 2026-12-22

This version still calls itself 0.1.0 (`overseer.__version__`, and the package that pip installs).

### Added

- Live commands while an agent works: `/steer <msg>` or `!<msg>` to redirect it, `/pause`, `/resume`, `/stop`, and `/queue`. Any other text waits for the next step.
- Pending Decisions: a local page, `/decisions`, `/answer`, and `overseer answer`.
- `{plan}` and `{task}` in `verify_command`, and `agent_files` to give a role its own instructions.
- The thoughts and tool calls of Antigravity are shown while it works.

### Changed

- Responses are drawn in blocks with a colored side bar, and links are clickable in terminals that support it.
- Overseer owns `git commit` and `git push`: agents are told to leave both to it.

### Fixed

- `overseer decisions` shows translated option and note fields.

## [0.1.0] - 2026-12-22

First public release: an interactive session, single prompts, and an autonomous loop that balances work across Claude Code, Codex, and Antigravity by their 5-hour and weekly quotas, with verification, cross-review, failover, separate account directories, and custom CLI agents.

[0.18.0]: https://github.com/paulohvfs/overseer/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/paulohvfs/overseer/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/paulohvfs/overseer/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/paulohvfs/overseer/compare/v0.14.2...v0.15.0
[0.14.2]: https://github.com/paulohvfs/overseer/compare/v0.14.1...v0.14.2
[0.14.1]: https://github.com/paulohvfs/overseer/compare/v0.14.0...v0.14.1
[0.14.0]: https://github.com/paulohvfs/overseer/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/paulohvfs/overseer/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/paulohvfs/overseer/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/paulohvfs/overseer/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/paulohvfs/overseer/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/paulohvfs/overseer/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/paulohvfs/overseer/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/paulohvfs/overseer/compare/4fa0b9e...v0.7.0
[0.6.0]: https://github.com/paulohvfs/overseer/compare/v0.5.0...4fa0b9e
[0.5.0]: https://github.com/paulohvfs/overseer/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/paulohvfs/overseer/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/paulohvfs/overseer/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/paulohvfs/overseer/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/paulohvfs/overseer/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/paulohvfs/overseer/releases/tag/v0.1.0
