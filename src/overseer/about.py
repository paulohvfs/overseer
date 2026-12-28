"""What each agent brings to a turn in a project: its skills, and the instructions that it reads."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import re
import subprocess
from typing import Any, Collection, Dict, Iterator, List, Tuple

from . import opencode
from .config import OverseerConfig
from .live import read_json
from .preflight import inside_repo, inspection_binary, inspection_env
from .words import runs_on
from .providers import ACCOUNT
from .specialists import EFFORTS, SPECIALISTS, plain_model, split_agy_model

MAX_TEXT_BYTES = 400_000
MODELS_TIMEOUT_SECONDS = 20
_FRONT_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)


@dataclasses.dataclass
class Text:
    """A file that the panel may show. `path` is what it is asked for by, and only what is listed is served."""

    title: str
    path: pathlib.Path
    group: str
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        home = str(pathlib.Path.home())
        shown = str(self.path)
        size = self.path.stat().st_size if self.path.is_file() else 0
        return {"title": self.title, "path": shown, "shown": f"~{shown[len(home):]}" if shown.startswith(home + os.sep) else shown, "group": self.group, "summary": self.summary, "bytes": size}


def read_text(path: pathlib.Path) -> str:
    try:
        with path.open("rb") as fh:
            return fh.read(MAX_TEXT_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


def front_matter(text: str) -> Dict[str, str]:
    """The `name:` and `description:` at the top of a skill. Only strings, which may go on in indented lines."""
    found = _FRONT_RE.match(text)
    values: Dict[str, str] = {}
    key = ""
    for line in found.group(1).splitlines() if found else ():
        named = re.match(r"^([\w-]+):\s*(.*)$", line)
        if named:
            key, value = named.group(1), named.group(2).strip()
            values[key] = "" if value in ("|", ">", "|-", ">-") else value.strip("'\"")
        elif key and line.startswith((" ", "\t")):
            values[key] = f"{values[key]} {line.strip()}".strip()
    return values


def _skills_in(directory: pathlib.Path, group: str) -> Iterator[Text]:
    try:
        folders = sorted(p for p in directory.iterdir() if (p / "SKILL.md").is_file())
    except OSError:
        return
    for folder in folders:
        about = front_matter(read_text(folder / "SKILL.md"))
        yield Text(about.get("name") or folder.name, folder / "SKILL.md", group, about.get("description", ""))


def _claude_chosen(*files: pathlib.Path) -> Dict[str, Any]:
    enabled: Dict[str, Any] = {}
    for settings in files:
        data = read_json(settings)
        chosen = data.get("enabledPlugins") if isinstance(data, dict) else None
        enabled.update(chosen if isinstance(chosen, dict) else {})
    return enabled


def extras_of(provider: str, config: OverseerConfig, env: Dict[str, str], without: Collection[str]) -> List[Dict[str, Any]]:
    """What comes from the account of the user into every project, and can be left out of this one: the plugins, unless the
    project itself asks for one, and the services that are connected to the account."""
    if provider != "claude":
        return []
    folder = config.repo_root / ".claude"
    ours, here = _claude_chosen(_account(provider, config, env) / "settings.json"), _claude_chosen(folder / "settings.json", folder / "settings.local.json")
    names = [name for name, on in sorted(ours.items()) if on and name not in here]
    return [*({"id": name, "group": f"Plugin: {name.split('@')[0]}", "on": name not in without} for name in names), {"id": ACCOUNT, "group": "Services of your Claude account", "on": ACCOUNT not in without}]


def left_out(provider: str, config: OverseerConfig, env: Dict[str, str], without: Collection[str]) -> List[str]:
    """Of what the user left out, what still comes from the account."""
    return [str(one["id"]) for one in extras_of(provider, config, env, without) if not one["on"]] if without else []


def _claude_plugins(home: pathlib.Path, root: pathlib.Path) -> Iterator[Tuple[str, str, pathlib.Path]]:
    """The plugins that are on for this project, and where each is installed."""
    enabled = _claude_chosen(home / "settings.json", root / ".claude" / "settings.json", root / ".claude" / "settings.local.json")
    installed = read_json(home / "plugins" / "installed_plugins.json")
    plugins = installed.get("plugins") if isinstance(installed, dict) else None
    for name, places in sorted(plugins.items()) if isinstance(plugins, dict) else ():
        if enabled.get(name) and isinstance(places, list):
            here = [p for p in places if isinstance(p, dict) and isinstance(p.get("installPath"), str)]
            here.sort(key=lambda p: p.get("projectPath") != str(root))
            if here:
                yield name, name.split("@")[0], pathlib.Path(here[0]["installPath"])


def _account(provider: str, config: OverseerConfig, env: Dict[str, str]) -> pathlib.Path:
    provider = runs_on(provider)
    if provider == "claude":
        return config.claude_config_dir(env=env)
    if provider == "codex":
        return config.codex_home_dir(env=env)
    if provider == "opencode":
        return opencode.config_file(env).parent
    if provider == "devin":
        return pathlib.Path(env.get("HOME") or pathlib.Path.home()) / ".config" / "devin"
    return pathlib.Path(env.get("HOME") or pathlib.Path.home()) / ".gemini"


def skills_of(provider: str, config: OverseerConfig, env: Dict[str, str], without: Collection[str] = ()) -> List[Text]:
    root, account, provider = config.repo_root, _account(provider, config, env), runs_on(provider)
    shared = pathlib.Path(env.get("HOME") or pathlib.Path.home()) / ".agents" / "skills"
    found: List[Text] = []
    if provider == "claude":
        found += _skills_in(root / ".claude" / "skills", "This project")
        found += _skills_in(account / "skills", "Yours")
        for plugin, name, place in _claude_plugins(account, root):
            found += _skills_in(place / "skills", f"Plugin: {name}") if plugin not in without else ()
    elif provider == "codex":
        found += _skills_in(root / ".agents" / "skills", "This project")
        found += _skills_in(account / "skills", "Yours")
        found += _skills_in(shared, "Shared by your agents")
        found += _skills_in(account / "skills" / ".system", "Came with Codex")
    elif provider == "antigravity":
        found += _skills_in(root / ".agents" / "skills", "This project")
        found += _skills_in(account / "skills", "Yours")
        found += _skills_in(account / "antigravity-cli" / "skills", "Yours")
        found += _skills_in(shared, "Shared by your agents")
        found += _skills_in(account / "antigravity-cli" / "builtin" / "skills", "Came with Antigravity")
    elif provider == "opencode":  # those of Claude Code are kept from it: see `OpenCodeAdapter`
        found += _skills_in(root / ".opencode" / "skills", "This project")
        found += _skills_in(root / ".agents" / "skills", "This project")
        found += _skills_in(account / "skills", "Yours")
        found += _skills_in(shared, "Shared by your agents")
    elif provider == "devin":
        found += _skills_in(root / ".devin" / "skills", "This project")
        found += _skills_in(root / ".agents" / "skills", "This project")
        found += _skills_in(account / "skills", "Yours")
        found += _skills_in(shared, "Shared by your agents")
    return found


def _of_claude_for_devin(root: pathlib.Path, account: pathlib.Path, env: Dict[str, str]) -> List[Tuple[pathlib.Path, str]]:
    """Devin reads those of Claude Code too, until its own settings say that it does not."""
    chosen = read_json(account / "config.json")
    others = chosen.get("read_config_from") if isinstance(chosen, dict) else None
    if isinstance(others, dict) and others.get("claude") is False:
        return []
    home = pathlib.Path(env.get("HOME") or pathlib.Path.home())
    return [(home / ".claude" / "CLAUDE.md", "For every project"), (root / "CLAUDE.md", "This project")]


def instructions_of(provider: str, config: OverseerConfig, env: Dict[str, str]) -> List[Text]:
    """The files that the CLI reads by itself, and those that Overseer puts before the prompt for a role."""
    root, account = config.repo_root, _account(provider, config, env)
    places = {
        "claude": [(account / "CLAUDE.md", "For every project"), (root / "CLAUDE.md", "This project"), (root / ".claude" / "CLAUDE.md", "This project"), (root / "CLAUDE.local.md", "This project")],
        "codex": [(account / "AGENTS.override.md", "For every project"), (account / "AGENTS.md", "For every project"), (root / "AGENTS.override.md", "This project"), (root / "AGENTS.md", "This project")],
        "antigravity": [(account / "GEMINI.md", "For every project"), (root / "GEMINI.md", "This project"), (root / "AGENTS.md", "This project"), *((p, "This project") for p in sorted((root / ".agents" / "rules").glob("*.md")))],
        "opencode": [(account / "AGENTS.md", "For every project"), (root / "AGENTS.md", "This project")],
        "devin": [(account / "AGENTS.md", "For every project"), (root / "AGENTS.md", "This project"), *((p, "This project") for p in sorted((root / ".devin" / "rules").glob("*.md"))), *_of_claude_for_devin(root, account, env)],
    }.get(runs_on(provider), [])
    found = [Text(path.name, path, group) for path, group in places if path.is_file()]
    for role, relative in config.agent_files.items():
        if (root / relative).is_file():
            found.append(Text(pathlib.Path(relative).name, root / relative, "For a role", f"Overseer puts it before the prompt when the role is {SPECIALISTS[role].label}."))
    if provider == "claude":
        for path in sorted((root / ".claude" / "agents").glob("*.md")):
            if path not in [t.path for t in found]:
                found.append(Text(path.name, path, "Helpers it can call", front_matter(read_text(path)).get("description", "")))
    return found


# --- The models that the user can choose ---------------------------------------------------------------------------

Models = List[Dict[str, Any]]


def models_of(provider: str, config: OverseerConfig, env: Dict[str, str]) -> Models:
    """Each with the efforts that it takes. The first is what applies when no model is chosen, where there is one."""
    if provider == "claude":
        return [{"id": name, "label": name.capitalize(), "efforts": list(EFFORTS)} for name in ("haiku", "sonnet", "opus", "fable")]
    if provider == "codex":
        account = _account(provider, config, env)
        data = read_json(account / "models_cache.json")
        models: Models = []
        for model in data.get("models") or [] if isinstance(data, dict) else []:
            if isinstance(model, dict) and isinstance(model.get("slug"), str) and model.get("visibility") == "list":
                levels = [str(level.get("effort")) for level in model.get("supported_reasoning_levels") or [] if isinstance(level, dict)]
                models.append({"id": model["slug"], "label": str(model.get("display_name") or model["slug"]), "efforts": [e for e in EFFORTS if e in levels] or list(EFFORTS)})
        # Without a choice, codex runs the model of its own settings. When that is not known: what every model takes.
        named = re.match(r"""[^\[]*?^model\s*=\s*["']([^"'\n]+)""", read_text(account / "config.toml"), re.MULTILINE)
        own = next((m for m in models if named and m["id"] == named.group(1)), None)
        efforts = own["efforts"] if own else [e for e in EFFORTS if all(e in m["efforts"] for m in models)] or list(EFFORTS)
        return [{"id": "", "label": f"{own['label']} (from Codex's settings)" if own else "Codex's own choice", "efforts": list(efforts)}, *models]
    if provider == "antigravity":
        return _agy_models(config, env)
    return _opencode_models(config, env) if provider == "opencode" else _devin_models(provider, config, env) if runs_on(provider) == "devin" else []


def _opencode_models(config: OverseerConfig, env: Dict[str, str]) -> Models:
    safe = inspection_env("opencode", config, env)
    binary = inspection_binary("opencode", config, safe)
    if binary and not inside_repo(os.path.join(safe.get("HOME", "/"), "file"), config.repo_root):
        try:
            return opencode.models(binary, safe)
        except opencode.NoAnswer:
            pass
    return []


def _devin_models(provider: str, config: OverseerConfig, env: Dict[str, str]) -> Models:
    """The free ones for one of the two agents that are Devin, and the others for the one that uses its plan."""
    safe = inspection_env(provider, config, env)
    binary = inspection_binary(provider, config, safe)
    told: Any = None
    if binary and not inside_repo(os.path.join(safe.get("HOME", "/"), "file"), config.repo_root):
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, RecursionError):
            told = json.loads(subprocess.run([binary, "models", "list", "--format", "json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=MODELS_TIMEOUT_SECONDS, env=safe, cwd="/", check=False).stdout)
    listed = [{**variant, "of": family} for family in (told.get("families") if isinstance(told, dict) else None) or [] for variant in family.get("variants") or []]
    of_this = [v for v in listed if v.get("model_uid") and (str(v.get("cost_tier")).lower() == "free") == (provider == "devin")]
    names = {str(v["model_uid"]): v for v in of_this} or {getattr(profile, f"{provider}_model"): {} for profile in SPECIALISTS.values()}
    families: Dict[str, Dict[str, Any]] = {}
    for name, variant in names.items():
        family, effort = split_agy_model(name)
        if effort:
            maker = variant.get("of") or {}
            if maker and str(maker.get("family_uid")).replace(".", "-") != family:
                continue  # one of the hundreds that it makes out of others, such as a pair of two models or a faster one
            called = str(maker.get("family_label") or "")
            cost = {"low cost": ", $", "med cost": ", $$", "high cost": ", $$$"}.get(str(variant.get("cost_tier")).lower(), "")
            families.setdefault(family, {"id": family, "label": f"{called or plain_model(family)}{cost}", "efforts": []})["efforts"].append(effort)
    for entry in families.values():
        entry["efforts"].sort(key=EFFORTS.index)
    return list(families.values())


def _agy_models(config: OverseerConfig, env: Dict[str, str]) -> Models:
    safe = inspection_env("antigravity", config, env)
    binary = inspection_binary("antigravity", config, safe)
    listing = ""
    if binary and not inside_repo(os.path.join(safe.get("HOME", "/"), "file"), config.repo_root):
        try:
            listing = subprocess.run([binary, "models"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=MODELS_TIMEOUT_SECONDS, env=safe, cwd="/", check=False).stdout
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    names = {line.split("\t")[0].strip(): line.partition("\t")[2].strip() for line in listing.splitlines() if re.match(r"^[a-z0-9.-]+\t", line)}
    if not names:  # it is not there, or did not answer: the ones that Overseer uses by itself
        names = {profile.agy_model: "" for profile in SPECIALISTS.values()}
    families: Dict[str, Dict[str, Any]] = {}
    for name, label in names.items():
        family, effort = split_agy_model(name)
        if effort:
            entry = families.setdefault(family, {"id": family, "label": re.sub(r"\s*\([^)]*\)$", "", label) or family, "efforts": []})
            entry["efforts"].append(effort)
    for entry in families.values():
        entry["efforts"].sort(key=EFFORTS.index)
    return list(families.values())
