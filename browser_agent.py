"""
browser_agent.py — Autonomous browser automation powered by `browser-use` + Playwright.

Features:
  - Uses the open-source `browser-use` library (with Playwright Chromium) to
    navigate websites, read DOM content, summarize multi-tab research, and fill
    forms without relying purely on screen coordinates.
  - Routes risky web actions (submitting forms, logging in, posting, checkout,
    deleting) through the Tier 2 HUD Safety Approval Card before executing.
  - Graceful read-only Playwright fallback when `browser-use` is not installed yet.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Callable, Optional


_RISKY_WEB_RE = re.compile(
    r"(?i)\b("
    r"submit|log\s*in|sign\s*in|password|credential|post|publish|"
    r"comment|send|checkout|purchase|buy|pay|delete\s+account|transfer"
    r")\b"
)


def is_risky_web_action(task_text: str) -> tuple[bool, str]:
    """Detect web tasks that should pause for Tier 2 operator confirmation."""
    m = _RISKY_WEB_RE.search(task_text or "")
    if m:
        return True, f"Detected sensitive web action keyword: '{m.group(0)}'."
    return False, ""


class BrowserAutomationAgent:
    """Wrapper around `browser-use` with Tier 2 approval gating & Playwright fallback."""

    def __init__(
        self,
        dry_run: bool = True,
        approval_cb: Optional[Callable[[str, str, str], bool]] = None,
        state_cb: Optional[Callable[[str, str], None]] = None,
        log_cb: Optional[Callable[[str, str], None]] = None,
    ):
        self.dry_run = bool(dry_run)
        self._approval_cb = approval_cb
        self._state_cb = state_cb
        self._log_cb = log_cb
        self.backend = self._detect_backend()

    @staticmethod
    def _detect_backend() -> str:
        try:
            import browser_use  # noqa: F401
            return "browser-use"
        except Exception:
            pass
        try:
            import playwright  # noqa: F401
            return "playwright-fallback"
        except Exception:
            return "unavailable"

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

    def _gate_if_risky(self, task: str) -> tuple[bool, str]:
        risky, reason = is_risky_web_action(task)
        if not risky:
            return True, ""
        if self._approval_cb is None:
            return False, f"Blocked risky web action ({reason}) — no HUD approval handler."
        ok = bool(self._approval_cb(f"Web: {task[:48]}", reason, "browser-use DOM"))
        if not ok:
            return False, f"Operator denied risky web action: {reason}"
        return True, ""

    def run_task_sync(self, task: str) -> str:
        """Synchronous convenience entry point for worker threads."""
        return asyncio.run(self.run_task(task))

    async def run_task(self, task: str) -> str:
        clean_task = (task or "").strip()
        if not clean_task:
            return "No browser task specified."

        allowed, deny_msg = self._gate_if_risky(clean_task)
        if not allowed:
            self._emit_state("BLOCKED", "Web action denied")
            return deny_msg

        if self.dry_run:
            self._emit_log("WEB", f"[DRY-RUN] Planned browser task via {self.backend}: {clean_task}")
            return f"[DRY-RUN] Browser task validated via '{self.backend}': {clean_task}"

        if self.backend == "browser-use":
            return await self._run_browser_use(clean_task)
        if self.backend == "playwright-fallback":
            return await self._run_playwright_summary(clean_task)
        return "Neither browser-use nor playwright is installed. Run: pip install browser-use && playwright install chromium"

    async def _run_browser_use(self, task: str) -> str:
        self._emit_state("ACTING", "Running browser-use agent…")
        try:
            from browser_use import Agent  # type: ignore

            llm = self._build_free_llm()
            if llm is None:
                return "Set GEMINI_API_KEY (free tier) or install Ollama LangChain adapter to run browser-use."
            agent = Agent(task=task, llm=llm)
            result = await agent.run()
            return str(result)[:600]
        except Exception as e:
            return f"browser-use error: {e}"
        finally:
            self._emit_state("IDLE", "Browser agent ready")

    @staticmethod
    def _build_free_llm() -> Any:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            try:
                from memory.config_manager import get_gemini_key
                key = (get_gemini_key() or "").strip()
            except Exception:
                key = ""
        if key:
            try:
                from browser_use.llm import ChatGoogle  # type: ignore
                return ChatGoogle(model="gemini-2.5-flash", api_key=key)
            except Exception:
                pass
            try:
                from langchain_google_genai import ChatGoogleGenerativeAI  # type: ignore
                return ChatGoogleGenerativeAI(model="gemini-2.5-flash", google_api_key=key)
            except Exception:
                pass
        return None

    async def _run_playwright_summary(self, task: str) -> str:
        """Read-only DOM extraction fallback when browser-use is not installed."""
        url_match = re.search(r"https?://\S+", task)
        if not url_match:
            return "Install browser-use (`pip install browser-use`) for autonomous navigation, or provide a full https:// URL for Playwright DOM summary."
        url = url_match.group(0).rstrip(".,;)")
        self._emit_state("ANALYZING", f"Reading DOM: {url[:32]}")
        try:
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                title = await page.title()
                body_text = await page.inner_text("body")
                await browser.close()
            snippet = " ".join(body_text.split())[:400]
            return f"[{title}] {snippet}"
        except Exception as e:
            return f"Playwright fetch error: {e}"
        finally:
            self._emit_state("IDLE", "Browser ready")
