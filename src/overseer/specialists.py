"""Specialist role profiles and model/effort mapping across providers."""

from __future__ import annotations

import dataclasses
import re
from typing import Dict, Mapping, Tuple


# From the least to the most. Not every model of every CLI has all of them.
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def split_agy_model(model: str) -> Tuple[str, str]:
    """Antigravity and Devin have the effort at the end of the name of the model: `gemini-4-neon-high`, `swe-2-1-high`."""
    family, _, effort = model.rpartition("-")
    return (family, effort) if family and effort in EFFORTS else (model, "")


def plain_model(model: str) -> str:
    """As its maker writes it: `opencode-go/kimi-k3.1-pro` is Kimi K3.1 Pro, `glm-5.4` is GLM-5.4, and `swe-2-1` is SWE-2.1."""
    first, _, rest = re.sub(r"(?<=\d)-(?=\d)", ".", model.rpartition("/")[2]).partition("-")
    if first in ("glm", "gpt", "swe"):
        return "-".join(filter(None, (first.upper(), rest.replace("-", " ").title())))
    return " ".join(word[:1].upper() + word[1:] for word in (first, *rest.split("-")) if word)


def split_opencode_model(model: str) -> Tuple[str, str]:
    """OpenCode has it there too, after a sign: `opencode-go/glm-5.4#high`."""
    family, _, effort = model.partition("#")
    return family, effort


@dataclasses.dataclass(frozen=True)
class SpecialistProfile:
    role: str
    label: str
    claude_model: str
    claude_effort: str
    codex_effort: str
    codex_sandbox: str
    agy_model: str
    opencode_model: str
    devin_model: str
    requires_vision: bool = False
    requires_cross_review: bool = False
    write_access: bool = True
    codex_model: str = ""  # what the configuration of codex says
    devin_plan_model: str = "claude-sonnet-5-6-high"

    def model_and_effort(self, provider: str) -> Tuple[str, str]:
        if provider == "claude":
            return self.claude_model, self.claude_effort
        if provider == "codex":
            return self.codex_model, self.codex_effort
        if provider == "antigravity":
            return split_agy_model(self.agy_model)
        if provider == "opencode":
            return split_opencode_model(self.opencode_model)
        if provider in ("devin", "devin_plan"):
            return split_agy_model(getattr(self, f"{provider}_model"))
        return "", ""

    def tuned_for(self, provider: str, choice: Mapping[str, str]) -> "SpecialistProfile":
        """This role with the model and the effort that the user chose for this provider. What is not chosen stays."""
        model, effort = self.model_and_effort(provider)
        model, effort = choice.get("model") or model, choice.get("effort") or effort
        if provider == "claude":
            return dataclasses.replace(self, claude_model=model, claude_effort=effort)
        if provider == "codex":
            return dataclasses.replace(self, codex_model=model, codex_effort=effort)
        if provider == "antigravity":
            return dataclasses.replace(self, agy_model=f"{model}-{effort}" if effort else model)
        if provider == "opencode":
            return dataclasses.replace(self, opencode_model=f"{model}#{effort}" if effort else model)
        if provider == "devin":
            return dataclasses.replace(self, devin_model=f"{model}-{effort}" if effort else model)
        if provider == "devin_plan":
            return dataclasses.replace(self, devin_plan_model=f"{model}-{effort}" if effort else model)
        return self

    def describe_for(self, provider: str) -> str:
        if provider == "claude":
            return f"{self.claude_model}/{self.claude_effort}"
        if provider == "codex":
            return f"{self.codex_model}/{self.codex_effort}" if self.codex_model else f"effort={self.codex_effort}"
        if provider == "antigravity":
            return self.agy_model
        if provider in ("opencode", "devin", "devin_plan"):
            model, effort = self.model_and_effort(provider)
            return "/".join(filter(None, (plain_model(model), effort)))
        return self.role


SPECIALISTS: Dict[str, SpecialistProfile] = {
    "chat": SpecialistProfile(
        role="chat",
        label="Assistant (interactive chat)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-medium",
        opencode_model="opencode-go/glm-5.3#low",
        devin_model="swe-2-1-medium",
        write_access=True,
    ),
    "implement": SpecialistProfile(
        role="implement",
        label="Implementer (standard)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-carbon-medium",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        write_access=True,
    ),
    "implement_strong": SpecialistProfile(
        role="implement_strong",
        label="Implementer (high-risk / retry)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#max",
        devin_model="swe-2-1-xhigh",
        write_access=True,
    ),
    "review": SpecialistProfile(
        role="review",
        label="Reviewer (first pass)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_cross_review=True,
        write_access=False,
    ),
    "re_review": SpecialistProfile(
        role="re_review",
        label="Reviewer (re-review)",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-medium",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_cross_review=True,
        write_access=False,
    ),
    "final_review": SpecialistProfile(
        role="final_review",
        label="Final Block Reviewer",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_cross_review=True,
        write_access=False,
    ),
    "visual": SpecialistProfile(
        role="visual",
        label="Visual / Screenshot Specialist",
        claude_model="sonnet",
        claude_effort="medium",
        codex_effort="medium",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-medium",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_vision=True,
        write_access=True,
    ),
    "explore": SpecialistProfile(
        role="explore",
        label="Explorer (read-only)",
        claude_model="sonnet",
        claude_effort="low",
        codex_effort="low",
        codex_sandbox="read-only",
        agy_model="gemini-4-hydrogen-medium",
        opencode_model="opencode-go/glm-5.3-flash#high",
        devin_model="swe-2-1-low",
        write_access=False,
    ),
    "plan": SpecialistProfile(
        role="plan",
        label="Planner (stories of an epic)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        write_access=False,
    ),
    "mediate": SpecialistProfile(
        role="mediate",
        label="Mediator (a story that the review keeps sending back)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_cross_review=True,  # who may review may do this
        write_access=False,
    ),
    "product_owner": SpecialistProfile(
        role="product_owner",
        label="Product owner (what the user wants, as stories)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="read-only",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#high",
        devin_model="swe-2-1-high",
        requires_cross_review=True,  # who may review may do this
        write_access=False,
    ),
    "investigate": SpecialistProfile(
        role="investigate",
        label="Investigator (deep debug / architecture)",
        claude_model="opus",
        claude_effort="high",
        codex_effort="high",
        codex_sandbox="workspace-write",
        agy_model="gemini-4-neon-high",
        opencode_model="opencode-go/glm-5.3#max",
        devin_model="swe-2-1-xhigh",
        write_access=True,
    ),
}

ROLE_ALIASES = {
    "conversar": "chat",
    "implementar": "implement",
    "implementar_forte": "implement_strong",
    "revisar": "review",
    "re_revisar": "re_review",
    "revisao_final": "final_review",
    "capturar": "visual",
    "explorar": "explore",
    "investigar": "investigate",
}


def get_specialist(role: str) -> SpecialistProfile:
    normalized = ROLE_ALIASES.get(role, role)
    return SPECIALISTS.get(normalized, SPECIALISTS["implement"])


# "Do not change", "no edits", "sem alterar", and what they may be about: everything, or the code.
_NOT = (
    r"(?:(?:i\s+)?(?:do\s+not|don['’]?t)(?:\s+(?:want\s+you|need|have)\s+to)?|you\s+(?:must|should)\s+not|never|"
    r"no(?:\s+need\s+to)?|without|n[aã]o(?:\s+(?:precisa|[eé]\s+(?:para|pra)))?|sem)\s+"
)
_EDIT = (
    r"(?:(?:make|making|start|fa[çz]a?|fazer)\s+)?(?:(?:any|code|nenhuma)\s+){0,2}"
    r"(?:chang(?:es?|ing)|edit(?:s|ing|e|a|ar)?|modif(?:y|ying|ications|ique|icar)|touch(?:ing)?|fix(?:ing)?|"
    r"writ(?:e|ing)|cod(?:e|ing)|implement(?:ing|e|a|ar)?|alter(?:ing|e|a|ar|a[çc](?:[oõ]es|[aã]o))?|"
    r"mud(?:e|a|ar|an[çc]as?)|mex(?:a|e|er)|to(?:ca|que|car)|corri(?:ja|ge|gir)|consert(?:e|a|ar)|escrev(?:a|e|er)|c[oó]digo)\b"
)
_EVERYTHING = r"\s+(?:anything|any\s+files?|(?:em\s+)?nada|nenhum\s+arquivo)\b"
_THE_CODE = r"\s+(?:to\s+)?(?:any\s+of\s+)?(?:(?:the|any|my|this|n?os?)\s+)?(?:code|files?|repo(?:sitory)?|it|them|c[oó]digo|arquivos?)\b"
_YET = r"(?:yet|for\s+now|ainda|por\s+enquanto)"
# Nothing else is named after it: neither "anything else" nor "any files outside src".
_CLAUSE_END = r"(?=\s*$|[,;:!?)\n]|\.(?!\w)|\s+[-–—(]|\s+(?:and|just|only|yet|now|for\s+now|please|e|s[oó]|apenas|ainda|por)\b)"
_CLAUSE_START = r"(?:^|[,;:.!?\n(–—-]\s*|\b(?:and|but|just|only|please|e|mas|favor)\s+)"
_IN_CLAUSE = r"(?:(?![,;:!?\n(]|\.(?!\w)).)*?"
_EDIT_NOTHING = (
    rf"(?:{_NOT}{_EDIT}{_EVERYTHING}|{_EDIT}\s+nothing\b|make\s+no\s+(?:changes|edits)\b|"
    rf"{_NOT}{_EDIT}(?:{_THE_CODE})?\s+{_YET}\b){_CLAUSE_END}"
)
# With no object: "no edits". Not to fix, or no code changes, leaves other work to be done.
_NO_EDITS = rf"{_NOT}(?!fix|corri|consert|(?:\w+\s+){{0,2}}c(?:ode|[oó]digo)\b){_EDIT}"
# "It closes without changing anything" tells what the software does.
_STATEMENT = (
    r"(?:the|it|this|that|these|those|my|our|when|if|after|there|\w+ing|i\s+(?!want|need|would|only|just)\w+|"
    r"os?|as?|ess[ae]s?|est[ae]s?|isso|isto|quando|se|ao|el[ae]|meus?|minhas?)\b"
)
_FORBIDS_EDITS = re.compile(
    rf"{_CLAUSE_START}{_EDIT_NOTHING}|"
    rf"^\W*(?:(?:please|por\s+favor)\W+)?{_NO_EDITS}{_CLAUSE_END}|"
    # Not in the middle of the text, where it may be the header of a generated file.
    rf"{_CLAUSE_START}{_NO_EDITS}(?:\W+(?:please|por\s+favor))?\W*$|"
    rf"(?:^|[,;:!?\n(]|\.(?!\w))\s*(?!\s|{_STATEMENT}){_IN_CLAUSE}\b{_EDIT_NOTHING}"
)
_SPARES_THE_CODE = re.compile(rf"\b{_NOT}{_EDIT}(?:{_THE_CODE})?{_CLAUSE_END}")
# What comes before the request itself: courtesy, and what is not to be done.
_OPENING = re.compile(
    r"\W*(?:(?:please|pls|now|then|and|but|just|only|ok(?:ay)?|hey|hi|(?:can|could|would|will)\s+you|"
    r"you\s+(?:can|may)|go\s+ahead|"
    r"i(?:\s+want|\s+need|\s+would\s+like|['’]d\s+like)\s+you\s+to|"
    r"por\s+favor|agora|e|mas|s[oó]|apenas|me|(?:voc[eê]\s+)?pode(?:ria)?|(?:quero|preciso|gostaria)\s+que(?:\s+voc[eê])?|"
    rf"{_EDIT_NOTHING}|{_NOT}{_EDIT}{_THE_CODE}{_CLAUSE_END}|{_NOT}(?:(?![,;:!?\n]|\.(?!\w)).)*)\b\W*)*"
)
_OBJECT = (
    r"(?:the|an?|it|them|all|any|every|each|my|our|your|its|this|that|these|those|what(?:ever)?|everything|\d\S*|"
    r"os?|as?|uma?|tudo|cada|ess[ae]s?|est[ae]s?|seus?|suas?|meus?|minhas?)"
)
_WRITE_VERB = (
    r"(?:(?:add|adjust|apply|build|bump|change|convert|correct|create|delete|edit|extract|fix|generate|implement|improve|"
    r"install|make|migrate|move|optimi[sz]e|refactor|remove|rename|repair|replace|resolve|revert|rewrite|simplify|solve|"
    r"translate|undo|update(?!\s+me\b)|upgrade|write|get\s+(?:\S+\s+){1,3}(?:fixed|green|passing|working)|"
    r"(?:adicion|ajust|alter|apag|arrum|atualiz|coloc|consert|cri|document|ger|implement|instal|melhor|mud|refator|"
    r"renome|simplific|troc)(?:a|e|ar|ue|ia|ie)|coloque|simplifique|troque|renomear|"
    r"corri(?:ja|ge|gir)|(?:escrev|remov|resolv)(?:a|e|er)|substitu(?:a|i|ir)|tradu(?:z|za|zir))\b|"
    # These are nouns too: "review the README and commit messages".
    rf"(?:clean|commit|document|drop|format|merge|patch|release|set|split|tag)(?:\s+up|\s+out)?(?=\s+{_OBJECT}\b|\W*$))"
)
_WRITE_OPENING = re.compile(_WRITE_VERB)
# "Review the module and fix what you find": reading first, but there is writing to do.
_WRITE_LATER = re.compile(r"(?:[,;.:\n][\s\-*]*|\b(?:and|then|just|only|e|depois|s[oó]|apenas)\s+)(?:please\s+)?" + _WRITE_VERB)
_DO_A = r"(?:(?:do|run|give\s+me|fa[çz]a?|fazer)\s+(?:an?|the|uma?)\s+)?"
_FINAL_REVIEW_OPENING = re.compile(_DO_A + r"(?:final\s+review|revis[aã]o\s+final)\b")
_RE_REVIEW_OPENING = re.compile(_DO_A + r"re-?(?:review|revis)")
_REVIEW_OPENING = re.compile(
    r"(?:(?:do|run|give\s+me|fa[çz]a?|fazer)\s+(?:an?|o|uma?)\s+(?:\w+\s+)?)?(?:review|audit|revisar?|revis[aã]o)\b|"
    # In English "revise" asks for a change, and "revise a" can be either language: an accent tells.
    r"revise\s+(?:(?:os?|est[ea]s?|ess[ea]s?|meus?|minhas?|seus?|suas?|tod[oa]s?|cada)\b|as?\s(?=.*[áâãàéêíóôõúç]))"
)
_EXPLORE_OPENING = re.compile(
    r"(?:where\s+is|explain|search\s+(?:for|the|in|through)|find\s+files|onde\s+fica|explica|explique)\s"
)
_READING_ROLES = (
    ("final_review", _FINAL_REVIEW_OPENING),
    ("re_review", _RE_REVIEW_OPENING),
    ("review", _REVIEW_OPENING),
    ("explore", _EXPLORE_OPENING),
)
# What only wants an answer: a question, or a verb of reading or telling.
_ASKS = (
    r"(?:analy[sz]e|ask|assess|audit|check|compare|confirm|consider|count|describe|discuss|estimate|evaluate|explain|"
    r"figure\s+out|find|flag|give\s+me|help\s+me\s+(?:to\s+)?understand|highlight|identify|inspect|investigate|"
    r"let\s+me\s+know|list|locate|look|note|outline|plan|point\s+out|propose|rank|rate|read|recommend|report|review|"
    r"search|see|show|suggest|summari[sz]e|take\s+an?(?:other)?\s+(?:\w+\s+)?look|tell|think|trace|verify|walk\s+me|"
    r"(?:i\s+)?(?:want|need)\s+(?:to\s+(?:know|see|understand)|an?\s+(?:explanation|plan))|"
    r"(?:quero|preciso)\s+(?:saber|entender|ver|uma?\s+(?:explica[cç][aã]o|plano))|ajud(?:a|e|ar)\s+a\s+entender|"
    r"(?:do|run|draft|fa[çz]a?|fazer)\s+(?:\w+\s+){1,2}(?:review|audit|analysis|plan|revis[aã]o|an[aá]lise|plano)|"
    r"d(?:[aáeê]|ar)\s+uma\s+olhada|"
    r"(?:ach|analis|apont|avali|compar|encontr|estim|fal|levant|list|mostr|olh|pens|planej|procur|revis)(?:a|e|ar)|"
    r"(?:busca|checa|explica|identifica|investiga|verifica)r?|busque|cheque|explique|identifique|investigue|verifique|"
    r"conf(?:ere|ira|erir)|desc(?:obre|obrir|ubra)|(?:descrev|entend)(?:a|e|er)|di(?:z|ga|zer)|l(?:eia|[eê]|er)|"
    r"prop(?:onha|[oõ]e|or)|resum(?:a|e|ir)|sug(?:ere|ira|erir)|ve(?:ja|r))\b"
)
_QUESTION = (
    r"(?:what|why|where|which|who(?:se)?|how|(?:when\s+)?(?:is|are|was|were|does|did|has|have|should|shall)|"
    r"(?:when\s+)?(?:do|can|could|would|will)\s+(?:i|we|you|it|they|the|this|that)|"
    r"por\s*qu[eê]|qual|quais|quem|como|onde|quando\s+(?:[eé]|foi)|(?:o\s+)?que|quant[oa]s?|existem?|tem|h[aá]|ser[aá])\b"
)
_READS = re.compile(rf"{_ASKS}|{_QUESTION}|\W*$")
# A question that opens like a statement ("O login usa cache?"), unless it is a polite order ("can you ...?").
_ENDS_AS_QUESTION = re.compile(r"(?:(?![!?\n]|\.(?!\w)).)*\?")
_POLITE = re.compile(r"\b(?:you|pode(?:ria)?)\b")
# "Harmonize the names", whatever the verb: something is done to an object, and it is neither reading nor running.
_ACT = (
    rf"(?:also\s+|please\s+)?(?!{_ASKS}|{_QUESTION}|{_OBJECT}\b|"
    r"(?:answer|give|name|paste|print|quote|share|state|respond[ae]|mand[ae]|"
    r"run|test|execute|benchmark|lint|measure|profile|if|whether|when|at|by|for|from|in|of|on|to|with|both|"
    r"n[aã]o|se|em|com|para|por|test[ae]|rod[ae])\b|"
    rf"\w*[^s\W]s\b)\w+\s+{_OBJECT}\b"
)
_ACTS_LATER = re.compile(rf"\b(?:and|then|e|depois)\s+{_ACT}")
_ONLY_ACTS = re.compile(rf"\b(?:just|only|s[oó]|apenas)\s+{_ACT}")
# Verbs of writing that order nothing: the ban, how it would be done, a question, and a text that is the answer itself.
_NO_ORDER = re.compile(
    rf"{_EDIT_NOTHING}|"
    r"\b(?:(?:how|what|where|which|whether|ways?|plan|steps)\s+(?:to|(?:you|we|i)(?:['’]d|\s+(?:would|could|should|can))|"
    r"(?:would|could|should|can|do)\s+(?:you|we|i))\b|(?:como|o\s+que)\s+(?:\w+\s+){0,2}?\w+[aei]r\b)"
    r"(?:(?![;!?\n]|\.(?!\w)|\b(?:then|depois)\b).)*|"
    rf"(?:^|(?<=[,;:.!?\n]))\s*{_QUESTION}(?:(?![!?\n]|\.(?!\w)).)*\?|"
    r"\b(?:write|create|make|escrev(?:a|e|er)|cri(?:a|e|ar))\s+(?:me\s+|down\s+|up\s+)?(?:(?:an?|the|your|uma?|o)\s+)?(?:\w+\s+)?"
    r"(?:analysis|explanation|list|overview|plan|proposal|report|summary|what|an[aá]lise|lista|plano|proposta|relat[oó]rio|resumo)\b|"
    # About the answer: "write it in English", "make it short".
    r"\b(?:write|escrev(?:a|e|er))\s+(?:it\s+|isso\s+)?(?:in|em)\s+(?:english|portuguese|spanish|ingl[eê]s|portugu[eê]s|espanhol)\b|"
    r"\bmake\s+(?:it|the\s+(?:answer|explanation))\s+(?:brief|clear|short|simple|quick|more|less)"
)
# "Describe the steps to build, install and configure it": all of it is what is asked.
_ASKING = re.compile(
    r"(?:^|(?<=[,;:.!?\n]))\W*(?:(?:and|but|so|just|only|please|now|(?:can|could)\s+you|e|mas|s[oó]|apenas|agora|por\s+favor|pode|me)\s+)*"
    rf"(?:{_ASKS}|{_QUESTION})(?:(?![;!?\n]|\.(?!\w)|\b(?:then|depois)\b).)*"
)
# Said to an agent that was told only to look.
_GO_AHEAD = re.compile(r"\b(?:go\s+ahead|do\s+it|pode\s+fazer|fa[cçz]a?\s+isso)\W*$")


def _split_opening(text: str) -> Tuple[str, str]:
    """The text in lower case, and the same from where the request itself starts."""
    # Long runs of blanks, as in a pasted log, would make the searches slow.
    lower = "\n".join(filter(None, (" ".join(line.split()) for line in text.lower().splitlines())))
    return lower, lower[_OPENING.match(lower).end():]  # type: ignore[union-attr]


def _orders_writing(lower: str, opening: str) -> bool:
    return bool(_WRITE_OPENING.match(opening) or _WRITE_LATER.search(lower))


def _forbids_writing(lower: str, opening: str) -> bool:
    """Whether a request says not to edit, and means all of it.

    "Do not change anything" does, unless an order to write stands next to it ("just fix the typo"). "Do not change
    the code" is only a limit of the work, unless the rest of the request wants nothing but an answer.
    """
    if _FORBIDS_EDITS.search(lower):
        # Another line may be a pasted log.
        near = "\n".join(line for line in lower.split("\n") if _FORBIDS_EDITS.search(line))
        near = _ASKING.sub(". ", _NO_ORDER.sub(". ", near))
        return not _orders_writing(near, _NO_ORDER.sub(". ", opening)) and not _ONLY_ACTS.search(near)
    if not _SPARES_THE_CODE.search(lower):
        return False
    polite = _POLITE.search(lower, 0, len(lower) - len(opening))
    if not _READS.match(opening) and (polite or not _ENDS_AS_QUESTION.match(opening)):
        return False
    rest = _NO_ORDER.sub(". ", lower)
    return not _orders_writing(rest, _NO_ORDER.sub(". ", opening)) and not _ACTS_LATER.search(rest)


def infer_role_from_instruction(text: str, *, autonomous: bool = False) -> str:
    """Infers the best specialist role from natural language.

    In the autonomous loop the role is always 'implement'. In interactive chat it defaults to
    'chat', which can also write. A read-only role is picked only when the request opens by
    asking for reading ("Review ...", "Explain ..."): the same words inside a sentence are
    usually about the code ("the search box is broken"), and the agent would be unable to edit.
    A request that says not to edit, and orders no edit next to it, gets a read-only role in any case.
    """
    if autonomous:
        # A goal is work to be done. A role that cannot write, or that leaves providers out, is
        # the user's explicit choice (`/role`), never a guess from a word in the goal.
        return "implement"
    lower, opening = _split_opening(text)
    reading = next((role for role, pattern in _READING_ROLES if pattern.match(opening)), "")
    if _forbids_writing(lower, opening):
        return reading or "explore"
    writes = _orders_writing(lower, opening)
    if reading and reading != "explore" and not writes and not _ACTS_LATER.search(lower):
        return reading
    if not writes and re.search(r"\b(screenshot|ui\s+check|captura)\b", lower):
        return "visual"
    if re.search(r"\b(root\s+cause|deep\s+debug|architecture|investigate|investiga)\b", lower):
        return "investigate"
    if reading == "explore" and not writes:
        return reading
    if re.search(r"\b(implement|task\s+\d+|tarefa\s+\d+|implementar)\b", lower):
        return "implement"
    return "chat"


def role_after_steer(role: str, steer: str) -> str:
    """The role of a turn that a steer restarts: another one only when the steer asks for the access that this
    one does not have. "Use the other file" or "explain it first" does not end the work it is about."""
    lower, opening = _split_opening(steer)
    forbids = _forbids_writing(lower, opening)
    if get_specialist(role).write_access:
        return infer_role_from_instruction(steer) if forbids else role
    if forbids:
        return role
    if _orders_writing(_NO_ORDER.sub(". ", lower), _NO_ORDER.sub(". ", opening)):
        return infer_role_from_instruction(steer)
    return "chat" if _GO_AHEAD.search(lower) else role
