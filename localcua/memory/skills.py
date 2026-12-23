"""Your skills: markdown files in ~/.localcua/skills that teach the agent procedures.

A skill file looks like this::

    ---
    name: expense-report
    description: Use when the task is filing an expense report in Concur.
    apps: Google Chrome, Safari
    sites: concur.com
    always: false
    enabled: true
    tools: browser_open
    ---
    1. Open https://www.concursolutions.com and ...

``description`` is the trigger: the agent sees every skill's name and description
and loads the body when it fits the task. A skill whose ``apps``/``sites`` match
the app or website on screen, or whose name and description share keywords with
the task, is loaded automatically. ``always: true`` loads it on every run.
``tools`` lists tools the skill needs: it is left out when any of them is not
offered, e.g. the browser_* tools when Playwright is not installed.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path
from typing import Iterable, Optional

from localcua.memory.store import keywords, scope_matches

NAME_RE = re.compile(r"[^a-z0-9-]+")
MAX_INJECTED = 3
FIRST_STARTERS = ("finder-and-files.md", "web-browsing.md")
MAX_INJECTED_CHARS = 5000


def slugify(name: str) -> str:
    slug = NAME_RE.sub("-", name.strip().lower()).strip("-")
    return slug[:64] or "skill"


def _split_list(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _truthy(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Skill:
    name: str
    description: str = ""
    body: str = ""
    apps: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)
    always: bool = False
    enabled: bool = True
    tools: list[str] = field(default_factory=list)  # needs these tools; skipped without them

    def to_dict(self) -> dict:
        return asdict(self)


def parse_skill(text: str, fallback_name: str = "skill") -> Skill:
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip()
            body = text[end + 4:].lstrip("\n")
    return Skill(
        name=slugify(meta.get("name") or fallback_name),
        description=meta.get("description", ""),
        body=body.strip(),
        apps=_split_list(meta.get("apps", "")),
        sites=_split_list(meta.get("sites", "")),
        always=_truthy(meta.get("always", "false")),
        enabled=_truthy(meta.get("enabled", "true")),
        tools=_split_list(meta.get("tools", "")),
    )


def render_skill(skill: Skill) -> str:
    return (
        "---\n"
        f"name: {skill.name}\n"
        f"description: {skill.description.replace(chr(10), ' ')}\n"
        f"apps: {', '.join(skill.apps)}\n"
        f"sites: {', '.join(skill.sites)}\n"
        f"always: {str(skill.always).lower()}\n"
        f"enabled: {str(skill.enabled).lower()}\n"
        + (f"tools: {', '.join(skill.tools)}\n" if skill.tools else "")
        + "---\n\n"
        f"{skill.body.strip()}\n"
    )


class SkillLibrary:
    def __init__(self, directory: Path):
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)

    def seed_starters(self) -> None:
        """Copy each starter skill once. New starters arrive with updates; one you deleted
        does not come back (the marker lists the ones already copied)."""
        marker = self.dir / ".seeded"
        seeded: set[str] = set()
        if marker.exists():
            seeded = {ln.strip() for ln in marker.read_text().splitlines() if ln.strip().endswith(".md")}
            if not seeded:  # written by an older version, which copied these two
                seeded = set(FIRST_STARTERS)
        starters = resources.files("localcua.memory").joinpath("starter_skills")
        for item in starters.iterdir():
            if not item.name.endswith(".md") or item.name in seeded:
                continue
            if not (self.dir / item.name).exists():
                with resources.as_file(item) as src:
                    shutil.copy(src, self.dir / item.name)
            seeded.add(item.name)
        marker.write_text("# starter skills copied here; delete files you do not want\n"
                          + "\n".join(sorted(seeded)) + "\n")

    def all(self) -> list[Skill]:
        skills = []
        for path in sorted(self.dir.glob("*.md")):
            try:
                skills.append(parse_skill(path.read_text(), fallback_name=path.stem))
            except (OSError, UnicodeDecodeError):
                continue
        return skills

    def enabled(self) -> list[Skill]:
        return [s for s in self.all() if s.enabled]

    def get(self, name: str) -> Optional[Skill]:
        want = slugify(name)
        for s in self.all():
            if s.name == want:
                return s
        return None

    def _path_for(self, name: str) -> Path:
        for path in self.dir.glob("*.md"):
            try:
                if parse_skill(path.read_text(), path.stem).name == name:
                    return path
            except (OSError, UnicodeDecodeError):
                continue
        return self.dir / f"{name}.md"

    def save(self, skill: Skill, old_name: Optional[str] = None) -> Skill:
        skill.name = slugify(skill.name)
        if old_name and slugify(old_name) != skill.name:
            self.delete(old_name)
        self._path_for(skill.name).write_text(render_skill(skill))
        return skill

    def delete(self, name: str) -> bool:
        path = self._path_for(slugify(name))
        if path.exists():
            path.unlink()
            return True
        return False

    # -- selection ---------------------------------------------------------
    @staticmethod
    def matches_context(skill: Skill, scopes: Iterable[str]) -> bool:
        scopes = list(scopes)
        return any(scope_matches(a, scopes) for a in skill.apps + skill.sites)

    @staticmethod
    def matches_task(skill: Skill, task: str) -> bool:
        task_words = set(keywords(task))
        if not task_words:
            return False
        name_words = {w for w in re.split(r"[-_]", skill.name) if len(w) >= 3}
        if name_words and name_words <= task_words:
            return True
        desc_words = set(keywords(skill.description)) - {"task", "tasks", "when", "user"}
        return len(desc_words & task_words) >= 2

    def select(self, task: str, scopes: Iterable[str], exclude: Iterable[str] = (),
               tools: Optional[Iterable[str]] = None) -> tuple[list[Skill], list[Skill]]:
        """Split enabled skills into (load now, list in the index). With ``tools``, skills
        that need a tool not in it are left out of both."""
        scopes = list(scopes)
        excluded = set(exclude)
        offered = set(tools) if tools is not None else None
        inject: list[Skill] = []
        rest: list[Skill] = []
        used = 0
        for s in self.enabled():
            if s.name in excluded:
                continue
            if offered is not None and not set(s.tools) <= offered:
                continue
            wanted = s.always or self.matches_context(s, scopes) or self.matches_task(s, task)
            if wanted and len(inject) < MAX_INJECTED and used + len(s.body) <= MAX_INJECTED_CHARS:
                inject.append(s)
                used += len(s.body)
            else:
                rest.append(s)
        return inject, rest
