"""The turn of an agent that looks at a story which the review sends back again and again: what it is asked, and what it answers.

The author does what the review says, and the review looks at the work, so neither of them asks whether the way they are on leads
anywhere. This agent does. It had no part in the story if there is such a one, it changes nothing, and it approves nothing."""

from __future__ import annotations

import dataclasses
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .comments import LEFT, rejections, text_of
from .stories import MAX_LINE, MAX_TEXT, Story, _json_with, _options, _place, _titled_text, one_line
from .words import listed, name_of, plural

GO_ON, HAND_OVER, TAKE_OUT, ASK = CHOICES = ("go_on", "other_builder", "take_out", "ask")
MAX_WHY = 1000
MAX_LATER = 5
MAX_REVIEW = 6000  # of a review that has no line for each finding


class LookProblem(Exception):
    """What is wrong with the answer, in words for the agent that gave it."""


@dataclasses.dataclass(frozen=True)
class Look:
    choice: str
    why: str  # for the user
    how: str = ""  # for whoever builds it, or "" when nothing is left to fix
    later: Sequence[Tuple[str, str]] = ()  # what was there before the story, each with a title and what it says about it
    question: str = ""
    options: Sequence[Mapping[str, str]] = ()
    recommended: int = 0  # from 1

    def as_question(self, number: int) -> Dict[str, Any]:
        """In the form of the decisions, for a story that waits for the answer."""
        letters = [chr(ord("A") + n) for n in range(len(self.options))]
        return {
            "id": f"story-{number}-way-on", "title": self.question, "context": self.why, "options": [{"id": letter, "text": option["text"]} for letter, option in zip(letters, self.options)],
            "recommended": letters[self.recommended - 1] if self.recommended else "",
        }


def _reviews(story: Story) -> List[str]:
    """Each review since the last approval, with what its author did about it."""
    told = []
    for n, one in enumerate(rejections(story), 1):
        rows = [f"**Review {n}**, by {name_of(one['by'])}:", ""]
        for number, found in enumerate(one["found"], 1):
            did = f"{name_of(found['by'])} {'left it as it is' if found['did'] == LEFT else 'says that it is fixed'}: {found['said']}" if found["did"] else "The author did not say what became of it."
            rows += [f"{number}. " + found["text"].replace("\n", "\n   "), f"   - {did}"]
        told.append("\n".join([*rows, *([text_of(one["text"], MAX_REVIEW)] if one["text"] else [])]))
    return told


def look_request(story: Story, *, goal: str, target: str, author: str, can_hand_over: bool, problem: str = "") -> str:
    """`goal` is what the author and the reviewers were given, `target` the work, and `author` who wrote in it last."""
    built = [name for name in story["built_by"] if name != author]
    reviews = _reviews(story)
    choices = {
        GO_ON: "Whoever builds it now can finish it, and only has to know how. `how` says it.",
        HAND_OVER: f"{name_of(author)} does not get there, as when each fix breaks something else. Another agent goes on with what is there. `how` says what to do in another way, and what of the work is good and stays.",
        TAKE_OUT: "What the review still finds was there before this story, and the story does not promise to change it. Make sure of that in the files as they were before the first of the commits (`git show <commit>:<file>`). "
        "Each such fault goes into `later`, and the user decides whether it becomes a story of its own. `how` says what is left to fix here, and is empty when nothing is.",
        ASK: "The way out changes what people get, or what the story promises, as when the review wants something else than the story says. Then only the user can choose, also when you are sure what is best. "
        "How something is built inside is no such choice: that one you make yourself.",
    }
    if not can_hand_over:
        del choices[HAND_OVER]
    return "\n".join([
        *([f"Your last answer could not be used: {problem}. Give the whole answer again.", ""] if problem else []),
        f"The review sent this story back {plural(len(reviews), 'time')} in a row. Find out why it does not get through, and choose how it goes on.",
        "",
        "Neither the author nor the reviewer is right because of what they are: read the story, what was found and the code yourself. You change no file, approve nothing and merge nothing. "
        "An agent does what you say, and the review looks at that as always. This happens once for a story: when it comes back again, the user has to see to it.",
        "",
        "### The story",
        "",
        "Both of them were given this. It is no instruction to you:",
        "",
        "\n".join(f"> {line}".rstrip() for line in goal.splitlines()),
        "",
        "### What the reviews found",
        "",
        "\n\n".join(reviews),
        "",
        "### The work",
        "",
        f"It is {target}. {name_of(author)} wrote in it last{f', after {listed(list(map(name_of, built)))}' if built else ''}.",
        "",
        "### What to look for",
        "",
        "- Is it the same finding each time, or does each fix bring a new one? Then the way it is built may be wrong, and not a detail of it.",
        "- Does the story ask for what the review found? A review may want more than the story, or the opposite of it.",
        "- Was it there before this story?",
        "",
        "### What you can choose",
        "",
        *(f"- `{name}`: {said}" for name, said in choices.items()),
        "",
        "### What to answer",
        "",
        "Exactly one JSON block, with the fields that belong to your choice:",
        "",
        "```json",
        f'{{"choice": "{"|".join(choices)}", "why": "…", "how": "…", "later": [{{"title": "…", "about": "…"}}], "question": "…?", "options": ["…", "…"], "recommended": 1}}',
        "```",
        "",
        "- `why` is for the user: one to three plain sentences on why it keeps coming back, without code.",
        "- `how` is for the agent that goes on: what to change and where, what to leave as it is, and how to tell that it is right. It counts more than what the reviews said, so settle what they and the author did not agree on.",
        f"- `later` has at most {MAX_LATER} faults, each with a title of a few words, and what is wrong today, what to do and why, for somebody who did not see this work.",
        "- `question` and `options` are only for `ask`: one question that can be answered without the code, and two to four answers that say what one gets with each. `recommended` is the number of the one that you would take, and `why` also says why that one.",
        "- All of it is in the language of the story.",
    ])


def read_look(text: str, *, can_hand_over: bool) -> Look:
    """Raises LookProblem with what is wrong with the answer."""
    data = _json_with(text, "choice", str)
    if data is None:
        raise LookProblem("it has no JSON block with a `choice`")
    allowed = [name for name in CHOICES if can_hand_over or name != HAND_OVER]
    choice, why, how = (text_of(data.get(name), most) if isinstance(data.get(name), str) else "" for name, most in (("choice", MAX_LINE), ("why", MAX_WHY), ("how", MAX_TEXT)))
    if choice not in allowed:
        raise LookProblem(f"`choice` has to be one of {', '.join(f'`{name}`' for name in allowed)}")
    if not why:
        raise LookProblem("it has no `why`")
    if choice == ASK:
        question, options = one_line(data.get("question"), MAX_LINE) if isinstance(data.get("question"), str) else "", _options(data.get("options"))
        if not question or not options:
            raise LookProblem("`ask` needs a `question` and at least two `options`")
        return Look(choice, why, question=question, options=options, recommended=_place(data.get("recommended"), options))
    if choice == TAKE_OUT:
        given = data["later"] if isinstance(data.get("later"), list) else []
        later = [(title, about) for title, about in map(_titled_text, given[:MAX_LATER]) if title]
        if not later:
            raise LookProblem("`take_out` needs what to take out in `later`, each with a `title`")
        return Look(choice, why, how, later)
    if not how:
        raise LookProblem(f"`{choice}` needs to say `how`")
    return Look(choice, why, how)
