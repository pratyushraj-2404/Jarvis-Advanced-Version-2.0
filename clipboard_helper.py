"""
clipboard_helper.py — Smart Clipboard Helper triggered by global hotkey Ctrl+Shift+E.

Uses `pynput` + `pyperclip` (with a zero-dependency Windows GetAsyncKeyState
fallback when pynput isn't installed yet). When triggered, reads the currently
copied text/code and emits it to the floating HUD pill so the user can click:
  Explain | Fix Error | Summarize | Translate
"""
from __future__ import annotations

import ctypes
import platform
import threading
import time
from typing import Callable, Optional

import pyperclip

try:
    from pynput import keyboard as _pynput_kb
    _HAVE_PYNPUT = True
except Exception:
    _pynput_kb = None
    _HAVE_PYNPUT = False


QUICK_ACTIONS = ("Explain", "Fix Error", "Summarize", "Translate")


class SmartClipboardHelper:
    """Global Ctrl+Shift+E listener with quick-action dispatcher."""

    def __init__(
        self,
        on_trigger: Optional[Callable[[str], None]] = None,
        on_result: Optional[Callable[[str, str], None]] = None,
        hotkey: str = "<ctrl>+<shift>+e",
    ):
        self.hotkey = hotkey
        self._on_trigger = on_trigger
        self._on_result = on_result
        self._listener = None
        self._win_thread: Optional[threading.Thread] = None
        self._win_stop = threading.Event()
        self._last_fire = 0.0
        self.backend = "manual"
        self.last_text = ""

    def read_clipboard(self) -> str:
        try:
            text = pyperclip.paste() or ""
            self.last_text = str(text)
            return self.last_text
        except Exception:
            return ""

    def trigger_now(self, override_text: Optional[str] = None) -> str:
        """Manually fire clipboard capture (used by hotkey handler and --dry-run)."""
        text = self.read_clipboard() if override_text is None else str(override_text)
        self.last_text = text
        if self._on_trigger and text.strip():
            try:
                self._on_trigger(text)
            except Exception:
                pass
        return text

    def start(self) -> str:
        """Start listening globally for Ctrl+Shift+E."""
        self.stop()
        if _HAVE_PYNPUT and _pynput_kb is not None:
            try:
                self._listener = _pynput_kb.GlobalHotKeys({
                    self.hotkey: self._debounced_trigger,
                })
                self._listener.daemon = True
                self._listener.start()
                self.backend = "pynput"
                return self.backend
            except Exception:
                self._listener = None

        if platform.system() == "Windows":
            self._win_stop.clear()
            self._win_thread = threading.Thread(
                target=self._poll_win_hotkey, name="ev-clipboard-hotkey", daemon=True
            )
            self._win_thread.start()
            self.backend = "win32-poll"
            return self.backend

        self.backend = "manual"
        return self.backend

    def _debounced_trigger(self) -> None:
        now = time.monotonic()
        if now - self._last_fire < 0.4:
            return
        self._last_fire = now
        self.trigger_now()

    def _poll_win_hotkey(self) -> None:
        VK_CONTROL = 0x11
        VK_SHIFT = 0x10
        VK_E = 0x45
        was_down = False
        while not self._win_stop.is_set():
            try:
                u32 = ctypes.windll.user32
                down = (
                    bool(u32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                    and bool(u32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                    and bool(u32.GetAsyncKeyState(VK_E) & 0x8000)
                )
                if down and not was_down:
                    self._debounced_trigger()
                was_down = down
            except Exception:
                break
            time.sleep(0.04)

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

    def run_quick_action(self, action: str, text: str) -> str:
        """Execute Explain / Fix Error / Summarize / Translate on copied text."""
        clean_text = (text or "").strip()
        if not clean_text:
            return "Clipboard is empty."

        from ev_core import generate_tactical_reply

        prompts = {
            "Explain": f"Explain this concisely in 2 sentences:\n{clean_text[:1500]}",
            "Fix Error": f"Identify the error and give the minimal fix in 2 sentences:\n{clean_text[:1500]}",
            "Summarize": f"Summarize the key points in 1-2 sentences:\n{clean_text[:1500]}",
            "Translate": f"Translate this clearly to English (or Hindi if already English) in 1-2 sentences:\n{clean_text[:1500]}",
        }
        prompt = prompts.get(action, f"{action}:\n{clean_text[:1500]}")
        reply = generate_tactical_reply(prompt)
        if "offline" in reply.lower():
            # Helpful local instant fallback summary when no API/Ollama is reachable
            lines = [ln for ln in clean_text.splitlines() if ln.strip()]
            reply = f"[{action}] Local preview ({len(clean_text)} chars, {len(lines)} lines): {lines[0][:120]}"
        if self._on_result:
            try:
                self._on_result(action, reply)
            except Exception:
                pass
        return reply
