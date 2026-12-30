"""
memory_store.py — Local-first persistent memory using SQLite + Markdown.

ZERO MAILBOX connections: all preferences, project notes, custom shortcuts,
action logs, social media drafts, and scheduled routines are stored strictly on
disk under `memory/`:
  - `memory/jarvis_memory.db`   (SQLite store)
  - `memory/notes/*.md`         (Markdown mirror for project/personal notes)
  - `memory/drafts/*.md`        (Social media drafts awaiting manual approval)
  - `memory/TODO.md`            (Local daily to-do list read by morning briefing)
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


def _default_memory_dir() -> Path:
    return Path(__file__).resolve().parent / "memory"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "note").strip()).strip("_").lower()
    return slug[:48] or "entry"


class LocalMemoryStore:
    """Thread-safe SQLite + Markdown local memory manager."""

    def __init__(self, memory_dir: Optional[Path] = None):
        self.memory_dir = Path(memory_dir) if memory_dir else _default_memory_dir()
        self.notes_dir = self.memory_dir / "notes"
        self.drafts_dir = self.memory_dir / "drafts"
        self.todo_path = self.memory_dir / "TODO.md"
        self.db_path = self.memory_dir / "jarvis_memory.db"
        self._lock = threading.RLock()

        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._ensure_starter_todo()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    md_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shortcuts (
                    trigger TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'INFO',
                    message TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS social_drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    platform TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    caption TEXT NOT NULL,
                    hashtags TEXT NOT NULL DEFAULT '',
                    md_path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft_pending_manual_approval',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skill_states (
                    name TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS saved_locations (
                    label TEXT PRIMARY KEY,
                    address TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    is_default INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS favorite_dishes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dish_name TEXT NOT NULL,
                    restaurant TEXT NOT NULL DEFAULT '',
                    preferred_provider TEXT NOT NULL DEFAULT 'any',
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
            """)
            conn.commit()

    def _ensure_starter_todo(self) -> None:
        if not self.todo_path.exists():
            today = datetime.now().strftime("%Y-%m-%d")
            self.todo_path.write_text(
                f"# Daily To-Do ({today})\n\n"
                "- [ ] Review Jarvis Advanced morning briefing\n"
                "- [ ] Drop study/project notes into `knowledge/` for local RAG\n"
                "- [ ] Test a `SKILL.md` plugin toggle in the Command Center Drawer\n",
                encoding="utf-8",
            )

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")

    # ── Preferences ──────────────────────────────────────────────────────────
    def set_preference(self, key: str, value: Any) -> None:
        val_str = json.dumps(value) if not isinstance(value, str) else value
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO preferences (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key.strip(), val_str, self._now()),
            )
            conn.commit()

    def get_preference(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM preferences WHERE key = ?", (key.strip(),)).fetchone()
        if row is None:
            return default
        raw = row["value"]
        try:
            return json.loads(raw)
        except Exception:
            return raw

    # ── Skill Toggle Persistence ─────────────────────────────────────────────
    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO skill_states (name, enabled, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled, updated_at=excluded.updated_at
                """,
                (name.strip(), 1 if enabled else 0, self._now()),
            )
            conn.commit()

    def get_skill_enabled(self, name: str, default: bool = True) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT enabled FROM skill_states WHERE name = ?", (name.strip(),)).fetchone()
        if row is None:
            return default
        return bool(row["enabled"])

    # ── Notes (SQLite + Markdown mirror) ─────────────────────────────────────
    def add_note(self, title: str, content: str, category: str = "general",
                 tags: Optional[list[str]] = None) -> dict[str, Any]:
        now = self._now()
        tag_str = ", ".join(t.strip() for t in (tags or []) if t.strip())
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        md_file = self.notes_dir / f"{stamp}_{_slugify(title)}.md"
        md_body = (
            f"# {title}\n\n"
            f"- **Category:** {category}\n"
            f"- **Tags:** {tag_str or 'none'}\n"
            f"- **Updated:** {now}\n\n"
            f"{content.strip()}\n"
        )
        md_file.write_text(md_body, encoding="utf-8")

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO notes (title, category, content, tags, md_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (title.strip(), category.strip(), content.strip(), tag_str, str(md_file), now, now),
            )
            conn.commit()
            note_id = int(cur.lastrowid)

        return {
            "id": note_id,
            "title": title.strip(),
            "category": category.strip(),
            "tags": tag_str,
            "md_path": str(md_file),
            "updated_at": now,
        }

    def search_notes(self, query: str = "", limit: int = 10) -> list[dict[str, Any]]:
        q = f"%{(query or '').strip()}%"
        with self._lock, self._connect() as conn:
            if not (query or "").strip():
                rows = conn.execute(
                    "SELECT * FROM notes ORDER BY updated_at DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM notes
                    WHERE title LIKE ? OR content LIKE ? OR tags LIKE ? OR category LIKE ?
                    ORDER BY updated_at DESC LIMIT ?
                    """,
                    (q, q, q, q, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    # ── Custom Shortcuts ─────────────────────────────────────────────────────
    def set_shortcut(self, trigger: str, action: str, description: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO shortcuts (trigger, action, description, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(trigger) DO UPDATE SET
                    action=excluded.action,
                    description=excluded.description,
                    updated_at=excluded.updated_at
                """,
                (trigger.strip().lower(), action.strip(), description.strip(), self._now()),
            )
            conn.commit()

    def get_shortcuts(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM shortcuts ORDER BY trigger ASC").fetchall()
        return [dict(r) for r in rows]

    # ── Action Logs ──────────────────────────────────────────────────────────
    def log_event(self, source: str, message: str, level: str = "INFO",
                  metadata: Optional[dict[str, Any]] = None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO action_logs (source, level, message, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    source.strip(),
                    level.strip().upper(),
                    str(message),
                    json.dumps(metadata or {}, ensure_ascii=False),
                    self._now(),
                ),
            )
            conn.commit()

    def get_recent_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM action_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Social Media Drafts (Local Markdown Only — No Auto-Posting) ──────────
    def save_social_draft(self, platform: str, topic: str, caption: str,
                          hashtags: str = "") -> dict[str, Any]:
        now = self._now()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        md_file = self.drafts_dir / f"{stamp}_{_slugify(platform)}_{_slugify(topic)}.md"
        md_text = (
            f"# {platform.title()} Draft — {topic}\n\n"
            f"- **Status:** Pending manual approval (no auto-posting)\n"
            f"- **Created:** {now}\n\n"
            f"## Caption\n\n{caption.strip()}\n\n"
            f"## Hashtags\n\n{hashtags.strip()}\n"
        )
        md_file.write_text(md_text, encoding="utf-8")

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO social_drafts (platform, topic, caption, hashtags, md_path, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'draft_pending_manual_approval', ?)
                """,
                (platform.strip(), topic.strip(), caption.strip(), hashtags.strip(), str(md_file), now),
            )
            conn.commit()
            draft_id = int(cur.lastrowid)

        return {
            "id": draft_id,
            "platform": platform.strip(),
            "topic": topic.strip(),
            "md_path": str(md_file),
            "status": "draft_pending_manual_approval",
        }

    # ── Today's Markdown To-Do List ──────────────────────────────────────────
    def get_today_todos(self, max_items: int = 5) -> list[str]:
        if not self.todo_path.exists():
            return []
        items: list[str] = []
        for line in self.todo_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("- [ ]"):
                items.append(s[5:].strip())
            elif s.startswith("* [ ]"):
                items.append(s[5:].strip())
            if len(items) >= max_items:
                break
        return items

    # ── Concierge Saved Locations & Favorite Dishes (SQLite) ─────────────────
    def save_location(self, label: str, address: str, notes: str = "",
                      is_default: bool = False) -> dict[str, Any]:
        clean_label = label.strip().lower()
        now = self._now()
        with self._lock, self._connect() as conn:
            if is_default:
                conn.execute("UPDATE saved_locations SET is_default = 0")
            conn.execute(
                """
                INSERT INTO saved_locations (label, address, notes, is_default, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(label) DO UPDATE SET
                    address=excluded.address,
                    notes=excluded.notes,
                    is_default=excluded.is_default,
                    updated_at=excluded.updated_at
                """,
                (clean_label, address.strip(), notes.strip(), 1 if is_default else 0, now),
            )
            conn.commit()
        return {"label": clean_label, "address": address.strip(), "is_default": bool(is_default)}

    def get_location(self, label: str) -> Optional[dict[str, Any]]:
        clean = (label or "").strip().lower()
        with self._lock, self._connect() as conn:
            if clean == "default":
                row = conn.execute(
                    "SELECT * FROM saved_locations WHERE is_default = 1 LIMIT 1"
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT * FROM saved_locations WHERE label = 'home' LIMIT 1"
                    ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM saved_locations WHERE label = ?", (clean,)
                ).fetchone()
        return dict(row) if row else None

    def list_locations(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM saved_locations ORDER BY is_default DESC, label ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve_location(self, name_or_address: str) -> str:
        """Resolve a saved nickname (e.g. 'Home', 'Station') to its stored address."""
        raw = (name_or_address or "").strip()
        if not raw:
            default_loc = self.get_location("default")
            return default_loc["address"] if default_loc else "Current Location"
        hit = self.get_location(raw)
        return hit["address"] if hit else raw

    def save_favorite_dish(self, dish_name: str, restaurant: str = "",
                           preferred_provider: str = "any", notes: str = "") -> dict[str, Any]:
        now = self._now()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM favorite_dishes WHERE lower(dish_name) = lower(?) AND lower(restaurant) = lower(?)",
                (dish_name.strip(), restaurant.strip()),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE favorite_dishes
                    SET preferred_provider = ?, notes = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (preferred_provider.strip().lower(), notes.strip(), now, existing["id"]),
                )
                dish_id = int(existing["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO favorite_dishes (dish_name, restaurant, preferred_provider, notes, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (dish_name.strip(), restaurant.strip(), preferred_provider.strip().lower(), notes.strip(), now),
                )
                dish_id = int(cur.lastrowid)
            conn.commit()
        return {
            "id": dish_id,
            "dish_name": dish_name.strip(),
            "restaurant": restaurant.strip(),
            "preferred_provider": preferred_provider.strip().lower(),
        }

    def list_favorite_dishes(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM favorite_dishes ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def find_favorite_dish(self, query: str) -> Optional[dict[str, Any]]:
        q = (query or "").strip().lower()
        with self._lock, self._connect() as conn:
            if not q:
                row = conn.execute(
                    "SELECT * FROM favorite_dishes ORDER BY updated_at DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM favorite_dishes
                    WHERE lower(dish_name) LIKE ? OR lower(restaurant) LIKE ?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (f"%{q}%", f"%{q}%"),
                ).fetchone()
        return dict(row) if row else None
