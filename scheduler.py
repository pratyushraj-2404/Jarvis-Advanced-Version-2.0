"""
scheduler.py — Lightweight SQLite-persisted local task scheduler.

Uses `schedule` (with a built-in fallback loop if `schedule` is not yet
installed) persisted in `memory/jarvis_memory.db` (`scheduled_tasks` table).
Ships with recurring local routines:
  - morning_briefing: CPU/RAM/battery snapshot + today's Markdown to-do list
  - ram_alert_check:  proactive RAM threshold notification
  - evening_backup_reminder: reminder to back up local `memory/` & `knowledge/`
Fires HUD toast notifications via callback (ZERO mailbox connections).
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

try:
    import schedule as _schedule_lib
    _HAVE_SCHEDULE = True
except Exception:
    _schedule_lib = None
    _HAVE_SCHEDULE = False


class LocalTaskScheduler:
    """SQLite-persisted recurring routine scheduler emitting HUD toast notifications."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        memory_store=None,
        system_monitor=None,
        on_toast: Optional[Callable[[str, str, str], None]] = None,  # (title, message, accent)
    ):
        self.memory = memory_store
        self.monitor = system_monitor
        self._on_toast = on_toast
        if db_path is not None:
            self.db_path = Path(db_path)
        elif memory_store is not None:
            self.db_path = Path(memory_store.db_path)
        else:
            self.db_path = Path(__file__).resolve().parent / "memory" / "jarvis_memory.db"

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sched = _schedule_lib.Scheduler() if _HAVE_SCHEDULE and _schedule_lib else None
        self._last_run_fallback: dict[str, float] = {}
        self.backend = "schedule" if _HAVE_SCHEDULE else "builtin-loop"

        self._init_db()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    schedule_expr TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
            """)
            conn.commit()

    def _seed_defaults(self) -> None:
        defaults = [
            ("morning_briefing", "Morning System Briefing", "morning_briefing", "daily@08:30"),
            ("ram_alert_check", "RAM Alert Check", "ram_alert_check", "every@15m"),
            ("evening_backup_reminder", "Evening Backup Reminder", "evening_backup_reminder", "daily@21:00"),
        ]
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            for tid, name, kind, expr in defaults:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO scheduled_tasks (id, name, kind, schedule_expr, enabled, updated_at)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (tid, name, kind, expr, now),
                )
            conn.commit()

    def list_tasks(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM scheduled_tasks ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def add_task(self, task_id: str, name: str, kind: str, schedule_expr: str, enabled: bool = True) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduled_tasks (id, name, kind, schedule_expr, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    kind=excluded.kind,
                    schedule_expr=excluded.schedule_expr,
                    enabled=excluded.enabled,
                    updated_at=excluded.updated_at
                """,
                (task_id, name, kind, schedule_expr, 1 if enabled else 0, now),
            )
            conn.commit()

    def _mark_ran(self, task_id: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE scheduled_tasks SET last_run = ? WHERE id = ?", (now, task_id))
            conn.commit()

    def build_morning_briefing(self) -> tuple[str, str]:
        """Compose morning briefing with CPU/RAM/battery snapshot + today's Markdown to-do."""
        sys_line = "Telemetry unavailable"
        if self.monitor is not None:
            snap = self.monitor.get_snapshot(interval=0.05)
            sys_line = snap.brief_line()
        else:
            try:
                import psutil
                cpu = psutil.cpu_percent(interval=0.05)
                ram = psutil.virtual_memory().percent
                bat = psutil.sensors_battery()
                bat_str = f"{bat.percent:.0f}%" if bat else "AC"
                sys_line = f"CPU {cpu:.0f}% • RAM {ram:.0f}% • BAT {bat_str}"
            except Exception:
                pass

        todos = self.memory.get_today_todos(max_items=3) if self.memory is not None else []
        todo_block = "\n".join(f"• {t}" for t in todos) if todos else "• No pending items in memory/TODO.md"
        date_str = datetime.now().strftime("%a %d %b")
        return f"Morning Briefing • {date_str}", f"{sys_line}\n{todo_block}"

    def run_task_now(self, task_id: str) -> tuple[str, str]:
        """Execute a scheduled routine immediately and emit a HUD toast notification."""
        accent = "#00E5FF"
        if task_id == "morning_briefing":
            title, msg = self.build_morning_briefing()
        elif task_id == "ram_alert_check":
            import psutil
            ram = psutil.virtual_memory().percent
            if ram >= 85.0:
                title, msg, accent = "RAM Alert Check", f"RAM elevated at {ram:.0f}%. Consider closing heavy apps.", "#F59E0B"
            else:
                title, msg = "RAM Check Nominal", f"RAM usage is healthy at {ram:.0f}%."
        elif task_id == "evening_backup_reminder":
            title = "Evening Backup Reminder"
            msg = "Back up local `memory/` and `knowledge/` Markdown + SQLite files."
            accent = "#A78BFA"
        else:
            title, msg = f"Task: {task_id}", "Scheduled routine executed locally."

        self._mark_ran(task_id)
        if self.memory is not None:
            self.memory.log_event("scheduler", f"Ran {task_id}: {msg.replace(chr(10), ' | ')}")
        if self._on_toast:
            try:
                self._on_toast(title, msg, accent)
            except Exception:
                pass
        return title, msg

    def start(self) -> str:
        """Start the background scheduler thread."""
        self.stop()
        self._stop.clear()
        if self._sched is not None:
            self._sched.clear()
            for task in self.list_tasks():
                if not task.get("enabled"):
                    continue
                tid = task["id"]
                expr = str(task.get("schedule_expr", ""))
                if expr.startswith("daily@"):
                    hhmm = expr.split("@", 1)[1]
                    self._sched.every().day.at(hhmm).do(self.run_task_now, tid)
                elif expr.startswith("every@") and expr.endswith("m"):
                    mins = max(1, int(expr.split("@", 1)[1][:-1]))
                    self._sched.every(mins).minutes.do(self.run_task_now, tid)

        self._thread = threading.Thread(target=self._loop, name="ev-scheduler", daemon=True)
        self._thread.start()
        return self.backend

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._sched is not None:
                    self._sched.run_pending()
                else:
                    now_hm = datetime.now().strftime("%H:%M")
                    now_ts = time.monotonic()
                    for task in self.list_tasks():
                        if not task.get("enabled"):
                            continue
                        tid = task["id"]
                        expr = str(task.get("schedule_expr", ""))
                        if expr == f"daily@{now_hm}" and (now_ts - self._last_run_fallback.get(tid, 0.0) > 70.0):
                            self._last_run_fallback[tid] = now_ts
                            self.run_task_now(tid)
                        elif expr.startswith("every@") and expr.endswith("m"):
                            mins = max(1, int(expr.split("@", 1)[1][:-1]))
                            if now_ts - self._last_run_fallback.get(tid, 0.0) >= mins * 60:
                                self._last_run_fallback[tid] = now_ts
                                self.run_task_now(tid)
            except Exception:
                pass
            self._stop.wait(1.0)
