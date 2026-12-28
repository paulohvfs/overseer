"""Who works in a repository, as the user chose in the panel: which agents build, which review, and whether anybody does.

Like the other choices of the user it is kept outside the repository. What is not chosen follows `overseer.json`.
"""

from __future__ import annotations

import dataclasses
import pathlib
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional

from .live import keep_json, project_dir, read_json
from .quotas import ProviderQuota
from .specialists import get_specialist
from .words import name_of

JOBS = ("build", "review")
# What an agent does not get until the user says so. OpenCode runs the models of many makers, Devin one of its own that is new,
# and a wrong review costs less than a wrong build.
AT_FIRST: Mapping[str, FrozenSet[str]] = {"opencode": frozenset({"build"}), "devin": frozenset({"build"})}
TEAM_NAME = "team.json"


def job_of(role: str) -> str:
    return "review" if get_specialist(role).requires_cross_review else "build"


@dataclasses.dataclass(frozen=True)
class Team:
    review: Optional[bool] = None  # None: what `cross_review` in overseer.json says
    spared: Mapping[str, FrozenSet[str]] = dataclasses.field(default_factory=dict)  # agent -> the jobs it does not get
    without: Mapping[str, FrozenSet[str]] = dataclasses.field(default_factory=dict)  # agent -> what comes from its account and is left out here

    def takes(self, provider: str, job: str) -> bool:
        return job not in self.spared.get(provider, AT_FIRST.get(provider, ()))

    def quotas_for(self, role: str, quotas: Dict[str, ProviderQuota]) -> Dict[str, ProviderQuota]:
        """The quotas as the router has to see them for this role: an agent that does not get the job has none."""
        job = job_of(role)
        return {
            name: quota.for_role(role) if self.takes(name, job) or quota.status == "unpaid" else ProviderQuota(provider=name, status="left_out", reason=f"you chose in the panel that it does not {job}" if name in self.spared else f"it does not {job} until you say so in the panel")
            for name, quota in quotas.items()
        }

    def as_used(self, provider: str, quota: ProviderQuota) -> ProviderQuota:
        """With a model for each job, it rests once none of the jobs that it gets has one with room."""
        seen = [quota.for_role(role) for role in ("implement", "review") if self.takes(provider, job_of(role))]
        return quota if not seen or any(each.eligible for each in seen) else seen[0]

    def with_choices(self, *, review: object = "", jobs: Mapping[str, Mapping[str, bool]] = {}) -> "Team":
        """`review` is None to follow overseer.json again, and "" to leave it as it is."""
        spared = {name: set(given) for name, given in {**AT_FIRST, **self.spared}.items() if name in self.spared or name in jobs}
        for name, given in jobs.items():
            for job, takes in given.items():
                (spared.setdefault(name, set()).discard if takes else spared.setdefault(name, set()).add)(job)
        return Team(self.review if review == "" else review, {name: frozenset(given) for name, given in spared.items() if given != AT_FIRST.get(name, set())}, self.without)  # type: ignore[arg-type]

    def with_extra(self, provider: str, extra: str, on: bool) -> "Team":
        left = self.without.get(provider, frozenset()) - {extra} if on else self.without.get(provider, frozenset()) | {extra}
        return dataclasses.replace(self, without={**{name: out for name, out in self.without.items() if name != provider}, **({provider: left} if left else {})})

    def in_words(self, providers: Iterable[str], *, review: bool, verify: bool, push: bool) -> str:
        """What these choices amount to, for the user."""
        names = list(providers)
        if not names:
            return "Nobody is left to work here."
        builders, reviewers = ([n for n in names if self.takes(n, job)] for job in JOBS)
        one, same = len(reviewers) == 1, review and builders == reviewers
        said = [f"{_named(builders)} build{'s' if len(builders) == 1 else ''}{' and review' + ('s its own work' if one else '') if same else ''}."] if builders else ["Nobody is left to build: pick another agent for it."]
        if not review:
            then = "goes up" if push else "counts as approved"
            said.append(f"Nobody reviews: a commit {then} {'when the checks pass' if verify else 'right away, because there are no checks either'}.")
        elif not reviewers:
            said.append("Nobody is left to review: pick another agent for it, or turn cross-review off.")
        elif not same:
            said.append(f"{_named(reviewers)} review{'s' if one else ''}{', its own work too' if one and reviewers[0] in builders else ''}.")
        if same and one:
            said.append("A second pair of eyes would catch more.")
        elif review and len(reviewers) > 1 and set(reviewers) & set(builders):
            said.append("Nobody reviews their own work if someone else can.")
        idle = [n for n in names if n not in builders and (n not in reviewers or not review)]
        if idle:
            said.append(f"{_named(idle)} {'is' if len(idle) == 1 else 'are'} left out.")
        return " ".join(said)


def _named(names: List[str]) -> str:
    shown = [name_of(name) for name in names]
    return " and ".join(filter(None, (", ".join(shown[:-1]), *shown[-1:])))


def load_team(repo_root: pathlib.Path) -> Team:
    directory = project_dir(repo_root)
    data = read_json(directory / TEAM_NAME if directory else None)
    if not isinstance(data, dict):
        return Team()
    raw, review = data.get("spared"), data.get("review")
    spared = {name: frozenset(job for job in JOBS if job in given) for name, given in (raw.items() if isinstance(raw, dict) else ()) if isinstance(given, list)}
    out = data.get("without")
    without = {name: frozenset(filter(None, map(str, given))) for name, given in (out.items() if isinstance(out, dict) else ()) if isinstance(given, list)}
    return Team(review if isinstance(review, bool) else None, {name: given for name, given in spared.items() if given or name in AT_FIRST}, without)


def save_team(repo_root: pathlib.Path, team: Team) -> None:
    directory = project_dir(repo_root)
    lists = {part: {name: sorted(given) for name, given in getattr(team, part).items()} for part in ("spared", "without")}
    keep_json(directory / TEAM_NAME if directory else None, {"review": team.review, **lists})
