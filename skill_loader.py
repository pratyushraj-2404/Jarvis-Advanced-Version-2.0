"""
skill_loader.py — Portable `SKILL.md` plugin loader for Jarvis Advanced.

Scans `skills/<plugin_name>/` at startup:
  - Reads `SKILL.md` (YAML frontmatter `---` with name, description, triggers,
    enabled + Markdown instruction body).
  - Optionally loads `handler.py` if it defines `handle(query, context=None) -> str`.
  - Persists enable/disable switches locally in `memory_store` (SQLite) so the
    HUD Command Center Drawer can toggle each skill live.
"""
from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Optional

import yaml


@dataclass
class SkillPlugin:
    name: str
    description: str
    triggers: list[str] = field(default_factory=list)
    instructions: str = ""
    folder: str = ""
    skill_md_path: str = ""
    has_handler: bool = False
    enabled: bool = True
    _handler: Optional[Callable[..., str]] = field(default=None, repr=False)

    def to_ui_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "triggers": list(self.triggers),
            "folder": self.folder,
            "has_handler": self.has_handler,
            "enabled": self.enabled,
        }


def parse_skill_md(path: Path) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter + Markdown instruction body from a SKILL.md file."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta: dict[str, Any] = {}
    body = raw.strip()

    if raw.lstrip().startswith("---"):
        m = re.match(r"^\s*---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", raw, flags=re.DOTALL)
        if m:
            try:
                loaded = yaml.safe_load(m.group(1))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
            body = m.group(2).strip()
    return meta, body


class SkillLoader:
    """Discovers, toggles, matches, and executes portable SKILL.md plugins."""

    def __init__(self, skills_dir: Optional[Path] = None, memory_store=None):
        self.skills_dir = Path(skills_dir) if skills_dir else (Path(__file__).resolve().parent / "skills")
        self.memory = memory_store
        self._skills: dict[str, SkillPlugin] = {}
        self.discover()

    def discover(self) -> list[SkillPlugin]:
        """Scan `skills/` for plugin subfolders containing SKILL.md."""
        self._skills.clear()
        if not self.skills_dir.exists():
            self.skills_dir.mkdir(parents=True, exist_ok=True)
            return []

        for sub in sorted(self.skills_dir.iterdir()):
            if not sub.is_dir() or sub.name.startswith("_"):
                continue
            md_path = sub / "SKILL.md"
            if not md_path.exists():
                continue
            meta, body = parse_skill_md(md_path)
            name = str(meta.get("name") or sub.name).strip()
            desc = str(meta.get("description") or "Portable SKILL.md plugin").strip()
            raw_triggers = meta.get("triggers") or []
            if isinstance(raw_triggers, str):
                triggers = [t.strip().lower() for t in raw_triggers.split(",") if t.strip()]
            else:
                triggers = [str(t).strip().lower() for t in raw_triggers if str(t).strip()]

            default_enabled = bool(meta.get("enabled", True))
            enabled = (
                self.memory.get_skill_enabled(name, default=default_enabled)
                if self.memory is not None
                else default_enabled
            )

            handler_fn = None
            handler_file = sub / "handler.py"
            if handler_file.exists():
                handler_fn = self._load_handler(name, handler_file)

            self._skills[name] = SkillPlugin(
                name=name,
                description=desc,
                triggers=triggers,
                instructions=body,
                folder=str(sub),
                skill_md_path=str(md_path),
                has_handler=handler_fn is not None,
                enabled=enabled,
                _handler=handler_fn,
            )
        return self.list_skills()

    @staticmethod
    def _load_handler(skill_name: str, handler_path: Path) -> Optional[Callable[..., str]]:
        try:
            spec = importlib.util.spec_from_file_location(f"ev_skill_{skill_name}", str(handler_path))
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            fn = getattr(mod, "handle", None)
            return fn if callable(fn) else None
        except Exception:
            return None

    def list_skills(self) -> list[SkillPlugin]:
        return list(self._skills.values())

    def list_for_ui(self) -> list[dict[str, Any]]:
        return [s.to_ui_dict() for s in self._skills.values()]

    def get(self, name: str) -> Optional[SkillPlugin]:
        return self._skills.get(name)

    def set_enabled(self, name: str, enabled: bool) -> bool:
        skill = self._skills.get(name)
        if skill is None:
            return False
        skill.enabled = bool(enabled)
        if self.memory is not None:
            self.memory.set_skill_enabled(name, skill.enabled)
        return True

    def match_trigger(self, query: str) -> Optional[SkillPlugin]:
        low = (query or "").lower()
        for skill in self._skills.values():
            if not skill.enabled:
                continue
            for trig in skill.triggers:
                if trig and trig in low:
                    return skill
        return None

    def execute_skill(self, name: str, query: str, context: Optional[dict[str, Any]] = None) -> str:
        skill = self._skills.get(name)
        if skill is None:
            return f"Skill '{name}' not found."
        if not skill.enabled:
            return f"Skill '{name}' is currently disabled."
        if skill._handler is not None:
            try:
                return str(skill._handler(query, context=context or {}))
            except Exception as e:
                return f"Skill '{name}' handler error: {e}"
        first_line = skill.instructions.splitlines()[0] if skill.instructions else skill.description
        return f"[{skill.name}] Active guidance: {first_line}"
