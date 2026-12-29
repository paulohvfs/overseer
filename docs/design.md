# The design of the panel

Read this before you add something to the panel. It is short on purpose: a page fills up one good idea at a time, and nobody notices which one was too many. In December 2026 the first page had 600 words and 60 controls, five phone screens of them. It took a new layout to get back to 130 and 23.

## Each page answers one question

| Page | Question | Not there |
| --- | --- | --- |
| Overview | Does it need me, and is it going well? | Settings, explanations, anything about one turn |
| Plan | What is wanted, and how far is it? | Who has how much quota |
| Overseer, in the plan | What do I want, and what would it take? | What the agents of a run do |
| Agents | Who does what, and what has each left? | The stories |
| An agent | What is it doing, and what do I tell it? | The other agents |
| Activity | What happened? | What happens now |
| Connections | What do the agents reach outside the project? | The computers of the user |
| Settings | What do I choose once? | What changes during a run |
| Run settings | What do I change while it runs? | What a run keeps to until its end |

## Where a new thing goes

Take the first line that fits:

1. **Nobody decides anything with it.** It does not go on a page. A log or a command of the terminal may have it.
2. **It waits for the user.** A row in "Needs you", with one button. No card, no banner and no badge of its own.
3. **It is out of the usual**, such as a limit that was reached. It takes the place of what the row says when all is well. It does not get a second line.
4. **It is a choice that is made once.** A row on the Settings page.
5. **It is a choice for this run.** A row in the run settings.
6. **It is a detail of something that has a page or a window.** Inside of that, one press away.
7. **It is about how something works.** The docs, not the page.

If none fits, the panel may not need it. If it still does, say which question of the table it answers.

## What the pages have room for

| | At most |
| --- | --- |
| Entries in the navigation | 5 |
| Parts of the overview, with those that show up only when there is something | 6 |
| Groups on the Settings page | 4 |
| Tabs of an agent | 6 |
| Choices in one group | 4 |
| Words on the overview, with two questions and two stories under way | 160 |
| Controls there, with those of the navigation | 30 |
| Height of the overview then | One screen on a computer, two on a phone |

In a project where nothing ran yet, the three questions of the first use take the place of the whole overview. One of them is open at a time.

`tests/test_look.py` counts what is in the files. Words, controls and height are counted in the browser, [as below](#before-you-commit). When something new does not fit, something else goes out first. Raising a number is a decision of its own, with its reason in the commit.

## Say it once

- One fact has one place. The number of open questions is on the Overview entry, and nowhere else in the navigation.
- The limits of 5 hours and of the week are always there for each agent, on the overview too: the user plans with both. The month shows up there once it is reached.
- When all is well, say nothing about it. "Ready" is enough. "Ready, waiting for its turn, with quota left" is not.
- A heading is not repeated by the line below it, and a button is not explained by a sentence next to it.
- A list shows its first few, with a button for the others. No text is cut with "…": shorten the sentence, or let it wrap.

## Words

- Plain English for somebody who has not read the docs, in sentence case. "Writes" and not "Implementation role".
- A button says what happens: "Add a story", "Stop now". A label is a noun, or what the switch does.
- An error says what happened and what to do, in one sentence.
- Names of files, flags and roles of the code stay out, unless the user has to type them.

## Looks

- **One bright thing on a screen:** the button of what comes next (`.btn.main`). The others are quiet.
- **One accent,** `--overseer`, for what is at work and what is on. Amber is for what waits for the user or is at a limit, red for what failed, green for what is done. The colors of the agents are for the agents.
- The recommended answer is green. It does not say "recommended".
- Spaces, letters, corners and weights come from the scale at the top of `panel.css`. A box inside a box is one too many: use a line or a space.
- An icon has one meaning, and a meaning has one icon. Look in `art/icons.svg` before you draw one. An icon alone needs a name for screen readers, and is only for what everybody knows, such as a cross or a bell.
- Both looks have the same content, sizes and places. `pro.css` changes colors, corners, the letter and the characters.
- Nothing moves without a reason, and nothing at all when the system asks for less motion.

## What gives a page away

A page that agents helped to make tends to get the same ornaments, and then it looks like all the others. The panel has none of them:

- Gradients, glows and glass on what is written, pressed or filled in. Light and shade are for the characters.
- Emoji, a sparkle for whatever an agent does, and labels in capitals.
- Exclamation marks, greetings ("Welcome back, Ana") and words that sell, such as "seamless" or "powerful".
- A number that does not say what it is part of, and a small chart next to each number.
- Something that breathes or moves while nothing is at work.

`tests/test_look.py` looks for those that can be found in the files. This list is adapted from [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky, CC BY 4.0.

## Phone and computer

Both are the first one. On a phone the thumb reaches the bottom bar, buttons are 44 px high, nothing scrolls sideways except the board, and a window comes from below. On a computer the text stays in a column that can be read, with what is looked up at its right.

## Before you commit

1. Does it answer the question of its page? What went out for it?
2. Run `python3 tools/look.py --pictures FOLDER`. It opens every page and window with many stories and long names, on a phone (400 px) and on a computer (1280 px), and finds what is covered, cut off or does nothing. A new page or window goes into its `places()`. Then look at the pictures yourself, and at the page in the light and in both looks.
3. Look at it empty, with one of it, while nothing runs, and when no agent has quota.
4. Reach it with the keyboard. The focus has to be seen.
5. Count, in the console of the browser:

   ```js
   [document.body.innerText.split(/\s+/).length, [...document.querySelectorAll('button, a, input, select')].filter((n) => n.getBoundingClientRect().height).length, document.documentElement.scrollHeight / innerHeight]
   ```

6. Run `python3 tools/test.py test_look`. It also finds styles, icons and functions that nothing uses any more: what goes out goes out whole.
7. Show a picture of it, from before and after, to who asked for it.
