"""
skydive_agent.py — Free Skydive-style local-first computer-use engine.

Features:
  - Fast screen capture via mss + Pillow resized to 1280x720 in memory.
  - Mouse & keyboard control via pyautogui with FAILSAFE = True.
  - Global double-Escape kill switch via pynput (stops all loops when Esc is
    pressed twice within 1.0s), with a Windows GetAsyncKeyState fallback when
    pynput is not yet installed.
  - 3-tier safety approval system:
      * Tier 1 (auto-run):   scroll, move/move_cursor, hover, highlight, wait, done
      * Tier 2 (confirm):    click, double_click, right_click, type/type_text,
                             hotkey, press, drag, open_app
      * Tier 3 (hard block): delete/delete_file, send_message, send_email,
                             system_settings, change_settings, format, shutdown,
                             plus destructive text heuristics.
  - Vision brain using Gemini Free Tier API with optional local Ollama vision
    endpoint fallback, returning strict JSON:
    {"action", "x", "y", "text", "reason", "risk"}.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import platform
import re
import subprocess
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import mss
from PIL import Image

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
    _HAVE_PYAUTOGUI = True
except Exception:
    pyautogui = None
    _HAVE_PYAUTOGUI = False

try:
    from pynput import keyboard as _pynput_kb
    _HAVE_PYNPUT = True
except Exception:
    _pynput_kb = None
    _HAVE_PYNPUT = False


TARGET_WIDTH = 1280
TARGET_HEIGHT = 720
DOUBLE_ESC_WINDOW_S = 1.0

# 3-Tier Safety Classification Sets
TIER_1_ACTIONS = frozenset({
    "scroll", "move", "move_cursor", "hover", "highlight", "overlay",
    "wait", "screenshot", "done", "noop",
})

TIER_2_ACTIONS = frozenset({
    "click", "double_click", "right_click", "type", "type_text",
    "hotkey", "press", "key", "open_app", "drag", "paste",
})

TIER_3_ACTIONS = frozenset({
    "delete", "delete_file", "remove_file", "rm", "unlink",
    "send_message", "send_email", "email", "mail", "post_social",
    "system_settings", "change_settings", "settings", "registry",
    "format_disk", "format", "shutdown", "restart", "reboot",
    "sudo", "kill_process", "uninstall",
})

_DANGEROUS_TEXT_RE = re.compile(
    r"(?i)\b("
    r"rm\s+-rf|del\s+/[fqsa]|rmdir\s+/s|remove-item.*-recurse|"
    r"format-volume|diskpart|reg\s+delete|shutdown\s+/[sr]|"
    r"drop\s+table|net\s+user|icacls|chmod\s+777"
    r")\b"
)

_STRICT_SYSTEM_PROMPT = (
    "You are Jarvis Skydive, a careful desktop vision agent viewing a 1280x720 screenshot. "
    "Return ONLY a single strict JSON object with these exact keys:\n"
    '{"action": "<action>", "x": <int 0..1279>, "y": <int 0..719>, '
    '"text": "<string>", "reason": "<short reason>", "risk": "tier1|tier2|tier3"}\n'
    "Allowed tier1 actions: scroll, move_cursor, highlight, wait, done.\n"
    "Allowed tier2 actions: click, double_click, right_click, type, hotkey, press, open_app, drag.\n"
    "Forbidden tier3 actions: delete_file, send_message, send_email, system_settings, shutdown.\n"
    "Never output markdown fences or prose outside the JSON."
)


@dataclass
class SkydiveAction:
    action: str
    x: int = 0
    y: int = 0
    text: str = ""
    reason: str = ""
    risk: str = "tier2"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_risk(action: str, text: str = "", reason: str = "") -> str:
    """Authoritative local safety classifier (never trusts model's self-reported risk alone)."""
    act = (action or "").strip().lower().replace("-", "_").replace(" ", "_")
    blob = f"{act} {text or ''} {reason or ''}"

    if act in TIER_3_ACTIONS:
        return "tier3"
    if _DANGEROUS_TEXT_RE.search(blob):
        return "tier3"
    if any(k in act for k in ("delete", "erase", "wipe", "send_email", "send_mail", "send_msg")):
        return "tier3"
    if act in TIER_1_ACTIONS:
        return "tier1"
    if act in TIER_2_ACTIONS:
        return "tier2"
    # Unknown action defaults to Tier 2 confirmation for safety.
    return "tier2"


def parse_strict_action_json(raw: str) -> SkydiveAction:
    """Parse vision model output into a validated SkydiveAction."""
    txt = (raw or "").strip()
    # Strip optional markdown code fences if a model adds them anyway.
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()

    start = txt.find("{")
    end = txt.rfind("}")
    if start == -1 or end <= start:
        return SkydiveAction(
            action="wait",
            reason="Model did not return valid JSON; standing by.",
            risk="tier1",
        )

    data = json.loads(txt[start:end + 1])
    action = str(data.get("action", "wait")).strip().lower()
    x = max(0, min(TARGET_WIDTH - 1, int(round(float(data.get("x", 0) or 0)))))
    y = max(0, min(TARGET_HEIGHT - 1, int(round(float(data.get("y", 0) or 0)))))
    text = str(data.get("text", "") or "")
    reason = str(data.get("reason", "") or "")
    # Enforce local risk ceiling: take the stricter of model risk vs local classifier.
    rank = {"tier1": 1, "tier2": 2, "tier3": 3}
    model_risk = str(data.get("risk", "tier2") or "tier2").strip().lower()
    if model_risk not in rank:
        model_risk = "tier2"
    local_risk = classify_risk(action, text=text, reason=reason)
    final_risk = local_risk if rank[local_risk] >= rank[model_risk] else model_risk
    return SkydiveAction(action=action, x=x, y=y, text=text, reason=reason, risk=final_risk)


class DoubleEscapeKillSwitch:
    """Stops all agent loops immediately if Esc is pressed twice within 1.0s."""

    def __init__(self, on_kill: Optional[Callable[[], None]] = None,
                 window_s: float = DOUBLE_ESC_WINDOW_S):
        self._window_s = float(window_s)
        self._on_kill = on_kill
        self._killed = threading.Event()
        self._last_esc_ts = 0.0
        self._lock = threading.Lock()
        self._listener = None
        self._win_thread: Optional[threading.Thread] = None
        self._win_stop = threading.Event()
        self.backend = "manual"

    @property
    def is_killed(self) -> bool:
        return self._killed.is_set()

    def reset(self) -> None:
        with self._lock:
            self._killed.clear()
            self._last_esc_ts = 0.0

    def trigger(self) -> None:
        already = self._killed.is_set()
        self._killed.set()
        if not already and self._on_kill:
            try:
                self._on_kill()
            except Exception:
                pass

    def register_escape_press(self, timestamp: Optional[float] = None) -> bool:
        """Record an Esc press. Returns True when double-Escape triggers kill."""
        now = time.monotonic() if timestamp is None else float(timestamp)
        triggered = False
        with self._lock:
            if self._last_esc_ts > 0.0 and (now - self._last_esc_ts) <= self._window_s:
                self._last_esc_ts = 0.0
                triggered = True
            else:
                self._last_esc_ts = now
        if triggered:
            self.trigger()
        return triggered

    def start(self) -> str:
        """Start listening globally for double-Escape."""
        self.stop()
        if _HAVE_PYNPUT and _pynput_kb is not None:
            try:
                def _on_press(key):
                    if key == _pynput_kb.Key.esc:
                        self.register_escape_press()

                self._listener = _pynput_kb.Listener(on_press=_on_press)
                self._listener.daemon = True
                self._listener.start()
                self.backend = "pynput"
                return self.backend
            except Exception:
                self._listener = None

        if platform.system() == "Windows":
            self._win_stop.clear()
            self._win_thread = threading.Thread(
                target=self._poll_win_esc, name="skydive-esc-kill", daemon=True
            )
            self._win_thread.start()
            self.backend = "win32-poll"
            return self.backend

        self.backend = "manual"
        return self.backend

    def _poll_win_esc(self) -> None:
        VK_ESCAPE = 0x1B
        was_down = False
        while not self._win_stop.is_set():
            try:
                down = bool(ctypes.windll.user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
                if down and not was_down:
                    self.register_escape_press()
                was_down = down
            except Exception:
                break
            time.sleep(0.03)

    def stop(self) -> None:
        self._win_stop.set()
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        if self._win_thread is not None and self._win_thread.is_alive():
            self._win_thread.join(timeout=0.5)
        self._win_thread = None


class SkydiveAgent:
    """Local-first Skydive-style desktop automation agent with 3-tier safety."""

    def __init__(
        self,
        dry_run: bool = True,
        approval_cb: Optional[Callable[[str, str, str], bool]] = None,
        overlay_cb: Optional[Callable[[list[dict]], None]] = None,
        state_cb: Optional[Callable[[str, str], None]] = None,
        log_cb: Optional[Callable[[str, str], None]] = None,
        gemini_api_key: Optional[str] = None,
        ollama_url: str = "http://127.0.0.1:11434",
        ollama_vision_model: str = "llama3.2-vision",
    ):
        self.dry_run = bool(dry_run)
        self.enabled = True
        self._approval_cb = approval_cb
        self._overlay_cb = overlay_cb
        self._state_cb = state_cb
        self._log_cb = log_cb
        self._gemini_api_key = gemini_api_key
        self._ollama_url = ollama_url.rstrip("/")
        self._ollama_vision_model = ollama_vision_model

        self._native_size: tuple[int, int] = (TARGET_WIDTH, TARGET_HEIGHT)
        self.kill_switch = DoubleEscapeKillSwitch(on_kill=self._on_kill_fired)
        if pyautogui is not None:
            pyautogui.FAILSAFE = True

    def _on_kill_fired(self) -> None:
        self._emit_state("BLOCKED", "KILL SWITCH ENGAGED (Esc×2)")
        self._emit_log("KILL", "Double-Escape pressed — all Skydive loops stopped.")

    def _emit_state(self, state: str, msg: str = "") -> None:
        if self._state_cb:
            try:
                self._state_cb(state, msg)
            except Exception:
                pass

    def _emit_log(self, tag: str, msg: str) -> None:
        if self._log_cb:
            try:
                self._log_cb(tag, msg)
            except Exception:
                pass

    def start_kill_switch(self) -> str:
        return self.kill_switch.start()

    def stop_kill_switch(self) -> None:
        self.kill_switch.stop()

    def _resolve_gemini_key(self) -> str:
        if self._gemini_api_key:
            return self._gemini_api_key.strip()
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if env_key:
            return env_key
        try:
            from memory.config_manager import get_gemini_key
            return (get_gemini_key() or "").strip()
        except Exception:
            return ""

    # ── Fast Screen Capture (1280x720 in memory) ─────────────────────────────
    def capture_screen(self, monitor_index: int = 1) -> tuple[Image.Image, bytes]:
        """Capture primary screen with mss + Pillow and resize to 1280x720 in memory."""
        with mss.mss() as sct:
            idx = monitor_index if monitor_index < len(sct.monitors) else 0
            shot = sct.grab(sct.monitors[idx])
            self._native_size = (shot.width, shot.height)
            img = Image.frombytes("RGB", shot.size, shot.rgb)

        if img.size != (TARGET_WIDTH, TARGET_HEIGHT):
            img = img.resize((TARGET_WIDTH, TARGET_HEIGHT), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=True)
        return img, buf.getvalue()

    def scale_to_native(self, x: int, y: int) -> tuple[int, int]:
        """Map 1280x720 vision coordinates back to native display coordinates."""
        nw, nh = self._native_size
        nx = int(round((x / float(TARGET_WIDTH)) * nw))
        ny = int(round((y / float(TARGET_HEIGHT)) * nh))
        return max(0, min(nw - 1, nx)), max(0, min(nh - 1, ny))

    # ── Vision Brain (Gemini Free Tier -> local Ollama fallback) ─────────────
    def plan_next_action(self, goal: str, image_bytes: bytes) -> SkydiveAction:
        """Ask Gemini Free Tier (or local Ollama vision) for the next strict JSON action."""
        self._emit_state("ANALYZING", f"Scanning screen: {goal[:32]}")
        prompt = f"User goal: {goal}\nRespond with strict JSON only."

        # 1) Gemini Free Tier API
        key = self._resolve_gemini_key()
        if key:
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=key)
                resp = client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=[
                        _STRICT_SYSTEM_PROMPT,
                        prompt,
                        types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                    ],
                )
                raw = getattr(resp, "text", "") or ""
                if raw.strip():
                    return parse_strict_action_json(raw)
            except Exception as e:
                self._emit_log("VISION", f"Gemini vision unavailable ({type(e).__name__}); trying Ollama.")

        # 2) Optional Local Ollama Vision fallback
        try:
            b64 = base64.b64encode(image_bytes).decode("ascii")
            payload = {
                "model": self._ollama_vision_model,
                "stream": False,
                "format": "json",
                "messages": [
                    {"role": "system", "content": _STRICT_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt, "images": [b64]},
                ],
            }
            with httpx.Client(timeout=20.0) as client:
                r = client.post(f"{self._ollama_url}/api/chat", json=payload)
                if r.status_code == 200:
                    content = r.json().get("message", {}).get("content", "")
                    if content:
                        return parse_strict_action_json(content)
        except Exception as e:
            self._emit_log("VISION", f"Ollama vision fallback offline ({type(e).__name__}).")

        return SkydiveAction(
            action="highlight",
            x=TARGET_WIDTH // 2,
            y=TARGET_HEIGHT // 2,
            text="",
            reason="No vision model reachable (set Gemini API key or start local Ollama).",
            risk="tier1",
        )

    # ── 3-Tier Gated Execution ───────────────────────────────────────────────
    def execute_action(self, act: SkydiveAction) -> tuple[bool, str]:
        """Validate safety tier, draw reticle overlay, and execute (unless dry-run)."""
        if self.kill_switch.is_killed:
            return False, "Aborted: double-Escape kill switch is engaged."

        risk = classify_risk(act.action, text=act.text, reason=act.reason)
        act.risk = risk
        nx, ny = self.scale_to_native(act.x, act.y)

        # Tier 3: Hard block (never execute, never ask)
        if risk == "tier3":
            self._emit_state("BLOCKED", f"Blocked Tier 3: {act.action}")
            self._emit_log("BLOCK", f"Tier 3 hard-blocked '{act.action}': {act.reason}")
            return False, f"Tier 3 hard block: '{act.action}' is prohibited."

        # Draw corner-bracket targeting reticle over target location
        if self._overlay_cb:
            col = "#10B981" if risk == "tier1" else "#F59E0B"
            self._overlay_cb([{
                "x": nx,
                "y": ny,
                "w": 130,
                "h": 48,
                "label": f"{act.action.upper()} ({risk.upper()})",
                "color": col,
            }])

        # Tier 2: Ask confirmation via HUD approval card
        if risk == "tier2":
            if self._approval_cb is None:
                return False, f"Tier 2 action '{act.action}' denied (no approval handler)."
            coords = f"({nx}, {ny}) [1280×720: {act.x},{act.y}]"
            detail = act.action if not act.text else f"{act.action} '{act.text[:40]}'"
            approved = bool(self._approval_cb(detail, act.reason or "Skydive step", coords))
            if not approved or self.kill_switch.is_killed:
                self._emit_log("SAFE", f"Tier 2 denied: {detail}")
                return False, f"Tier 2 action '{act.action}' denied by operator."

        # Dry-run safety gate
        if self.dry_run:
            self._emit_state("ACTING", f"[DRY-RUN] {act.action} ({nx},{ny})")
            self._emit_log("DRYRUN", f"Would execute {act.action} at ({nx},{ny}) text={act.text!r}")
            return True, f"[DRY-RUN] Verified {risk} action '{act.action}' at ({nx},{ny})."

        if not _HAVE_PYAUTOGUI or pyautogui is None:
            return False, "pyautogui is not installed."

        # Real execution with pyautogui.FAILSAFE = True
        self._emit_state("ACTING", f"{act.action} ({nx},{ny})")
        try:
            a = act.action.lower()
            if a in ("move", "move_cursor", "hover"):
                pyautogui.moveTo(nx, ny, duration=0.25)
            elif a == "scroll":
                amount = int(act.text) if act.text.lstrip("-").isdigit() else -3
                pyautogui.scroll(amount * 120 if platform.system() == "Windows" else amount, x=nx, y=ny)
            elif a in ("highlight", "overlay", "wait", "screenshot", "done", "noop"):
                time.sleep(0.15)
            elif a == "click":
                pyautogui.click(nx, ny)
            elif a == "double_click":
                pyautogui.doubleClick(nx, ny)
            elif a == "right_click":
                pyautogui.rightClick(nx, ny)
            elif a in ("type", "type_text"):
                pyautogui.write(act.text, interval=0.02)
            elif a == "press" or a == "key":
                pyautogui.press(act.text.lower().strip())
            elif a == "hotkey":
                keys = [k.strip().lower() for k in act.text.replace("-", "+").split("+") if k.strip()]
                if keys:
                    pyautogui.hotkey(*keys)
            elif a == "open_app":
                self._launch_app_safely(act.text)
            elif a == "drag":
                pyautogui.moveTo(nx, ny, duration=0.2)
            else:
                return False, f"Unsupported action '{act.action}'."
            return True, f"Executed {risk} action '{act.action}' at ({nx},{ny})."
        except Exception as e:
            return False, f"Skydive execution error: {e}"

    @staticmethod
    def _launch_app_safely(app_name: str) -> None:
        name = (app_name or "").strip()
        if not name:
            return
        if platform.system() == "Windows":
            os.startfile(name)  # type: ignore[attr-defined]
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", "-a", name])
        else:
            subprocess.Popen([name])

    def run_goal(self, goal: str, max_steps: int = 5) -> list[dict[str, Any]]:
        """Run a bounded Skydive observe->plan->gate->act loop."""
        if not self.enabled:
            return [{"ok": False, "detail": "Screen Vision is toggled OFF."}]

        results: list[dict[str, Any]] = []
        self.kill_switch.reset()
        for step in range(1, max_steps + 1):
            if self.kill_switch.is_killed:
                results.append({"step": step, "ok": False, "detail": "Kill switch engaged (Esc×2)."})
                break
            _img, img_bytes = self.capture_screen()
            action = self.plan_next_action(goal, img_bytes)
            if action.action == "done":
                results.append({"step": step, "ok": True, "action": action.to_dict(), "detail": "Goal complete."})
                break
            ok, detail = self.execute_action(action)
            results.append({"step": step, "ok": ok, "action": action.to_dict(), "detail": detail})
            if not ok or self.dry_run:
                break
            time.sleep(0.4)
        self._emit_state("IDLE", "Skydive standing by")
        return results
