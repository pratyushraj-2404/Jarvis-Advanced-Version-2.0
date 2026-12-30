"""
system_monitor.py — Local system awareness & proactive telemetry alerts.

Monitors CPU, RAM, battery, disk usage, and active window/app title via psutil
(plus zero-subprocess ctypes foreground window detection on Windows). Fires
cooldown-gated proactive HUD alerts on spikes or low battery.

Note: Existing actions/system_monitor.py is preserved untouched for Jarvis 2.0.
"""
from __future__ import annotations

import ctypes
import platform
import threading
import time
from dataclasses import dataclass, asdict
from typing import Callable, Optional

import psutil


def get_active_window_title() -> str:
    """Return the title of the currently focused window without spawning subprocesses."""
    system = platform.system()
    if system == "Windows":
        try:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if not hwnd:
                return ""
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.strip()
        except Exception:
            return ""
    if system == "Darwin":
        try:
            import subprocess
            out = subprocess.check_output(
                ["osascript", "-e", 'tell application "System Events" to get name of first process whose frontmost is true'],
                timeout=1.5,
            )
            return out.decode("utf-8", errors="ignore").strip()
        except Exception:
            return ""
    return ""


@dataclass
class SystemSnapshot:
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    battery_percent: Optional[float]
    battery_plugged: Optional[bool]
    disk_percent: float
    active_window: str
    uptime_str: str
    timestamp: float

    def to_dict(self) -> dict:
        return asdict(self)

    def brief_line(self) -> str:
        bat = (
            f"{self.battery_percent:.0f}%{' (charging)' if self.battery_plugged else ''}"
            if self.battery_percent is not None
            else "AC"
        )
        return f"CPU {self.cpu_percent:.0f}% • RAM {self.ram_percent:.0f}% • BAT {bat}"


class SystemAwarenessMonitor:
    """Background psutil monitor emitting telemetry updates and proactive HUD alerts."""

    def __init__(
        self,
        cpu_threshold: float = 90.0,
        ram_threshold: float = 88.0,
        battery_low_threshold: float = 20.0,
        cooldown_s: float = 180.0,
        poll_interval_s: float = 2.0,
        on_snapshot: Optional[Callable[[SystemSnapshot], None]] = None,
        on_alert: Optional[Callable[[str, str, str], None]] = None,  # (title, msg, accent)
    ):
        self.cpu_threshold = float(cpu_threshold)
        self.ram_threshold = float(ram_threshold)
        self.battery_low_threshold = float(battery_low_threshold)
        self.cooldown_s = float(cooldown_s)
        self.poll_interval_s = float(poll_interval_s)
        self._on_snapshot = on_snapshot
        self._on_alert = on_alert

        self._last_alert: dict[str, float] = {}
        self._cpu_streak = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.latest: Optional[SystemSnapshot] = None

    def get_snapshot(self, interval: float = 0.1) -> SystemSnapshot:
        cpu = float(psutil.cpu_percent(interval=interval))
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        bat_info = None
        try:
            bat_info = psutil.sensors_battery()
        except Exception:
            bat_info = None

        uptime_s = max(0.0, time.time() - psutil.boot_time())
        uh = int(uptime_s // 3600)
        um = int((uptime_s % 3600) // 60)

        snap = SystemSnapshot(
            cpu_percent=round(cpu, 1),
            ram_percent=round(float(mem.percent), 1),
            ram_used_gb=round(mem.used / (1024 ** 3), 2),
            ram_total_gb=round(mem.total / (1024 ** 3), 2),
            battery_percent=round(float(bat_info.percent), 1) if bat_info is not None else None,
            battery_plugged=bool(bat_info.power_plugged) if bat_info is not None else None,
            disk_percent=round(float(disk.percent), 1),
            active_window=get_active_window_title(),
            uptime_str=f"{uh}h {um}m",
            timestamp=time.time(),
        )
        self.latest = snap
        return snap

    def _can_alert(self, key: str) -> bool:
        return (time.monotonic() - self._last_alert.get(key, 0.0)) >= self.cooldown_s

    def check_alerts(self, snap: Optional[SystemSnapshot] = None) -> list[tuple[str, str]]:
        """Evaluate snapshot thresholds and emit cooldown-gated HUD alerts."""
        snap = snap or self.get_snapshot(interval=0.05)
        alerts: list[tuple[str, str]] = []

        if snap.cpu_percent >= self.cpu_threshold:
            self._cpu_streak += 1
            if self._cpu_streak >= 2 and self._can_alert("cpu"):
                self._last_alert["cpu"] = time.monotonic()
                alerts.append(("CPU SPIKE", f"CPU load at {snap.cpu_percent:.0f}% (window: {snap.active_window or 'desktop'})."))
        else:
            self._cpu_streak = 0

        if snap.ram_percent >= self.ram_threshold and self._can_alert("ram"):
            self._last_alert["ram"] = time.monotonic()
            alerts.append((
                "MEMORY HIGH",
                f"RAM at {snap.ram_percent:.0f}% ({snap.ram_used_gb:.1f}/{snap.ram_total_gb:.1f} GB).",
            ))

        if (
            snap.battery_percent is not None
            and not snap.battery_plugged
            and snap.battery_percent <= self.battery_low_threshold
            and self._can_alert("battery")
        ):
            self._last_alert["battery"] = time.monotonic()
            alerts.append((
                "BATTERY LOW",
                f"Battery at {snap.battery_percent:.0f}% on discharge. Connect charger soon.",
            ))

        if self._on_alert:
            for title, msg in alerts:
                try:
                    self._on_alert(title, msg, "#FF5252" if "LOW" in title else "#F59E0B")
                except Exception:
                    pass
        return alerts

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ev-sys-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                snap = self.get_snapshot(interval=0.1)
                if self._on_snapshot:
                    self._on_snapshot(snap)
                self.check_alerts(snap)
            except Exception:
                pass
            self._stop.wait(self.poll_interval_s)
