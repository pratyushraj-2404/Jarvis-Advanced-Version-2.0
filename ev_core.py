"""
ev_core.py — E.V. Core voice loop, tactical persona, command router & social drafts.

- Local STT via faster-whisper (lazy-loaded).
- Offline TTS via Kokoro TTS (kokoro / kokoro_onnx), falling back gracefully
  to local pyttsx3 / Windows SAPI so offline voice works immediately.
- Push-to-talk hotkey + optional wake-word toggle.
- Concise, calm, tactical E.V. persona (1-2 sentences, zero fluff).
- Social Media Helper generating local Markdown drafts saved under memory/drafts/
  for manual approval (never auto-posting).
"""
from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Callable, Optional

import httpx


EV_PERSONA_PROMPT = (
    "You are E.V., the tactical AI HUD assistant for Jarvis Advanced. "
    "Respond in 1-2 crisp, calm, technical sentences with no filler, no emojis, "
    "and no verbose chatter."
)


class EvVoiceEngine:
    """Local-first STT (faster-whisper) and offline TTS (Kokoro with pyttsx3 fallback)."""

    def __init__(
        self,
        whisper_model_size: str = "base",
        kokoro_voice: str = "af_heart",
        on_audio_level: Optional[Callable[[float], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ):
        self.whisper_model_size = whisper_model_size
        self.kokoro_voice = kokoro_voice
        self.enabled = True
        self.wake_word_enabled = False
        self._on_audio_level = on_audio_level
        self._on_log = on_log

        self._whisper = None
        self._kokoro = None
        self._pyttsx = None
        self._lock = threading.Lock()
        self.stt_backend = "unavailable"
        self.tts_backend = "unavailable"

    def _log(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log("VOICE", msg)
            except Exception:
                pass

    def ensure_stt(self) -> str:
        """Lazy-load faster-whisper for offline speech-to-text."""
        if self._whisper is not None:
            return self.stt_backend
        try:
            from faster_whisper import WhisperModel
            self._whisper = WhisperModel(self.whisper_model_size, device="cpu", compute_type="int8")
            self.stt_backend = f"faster-whisper:{self.whisper_model_size}"
            self._log(f"STT ready ({self.stt_backend}).")
        except Exception as e:
            self.stt_backend = "unavailable"
            self._log(f"faster-whisper not loaded ({type(e).__name__}). Install: pip install faster-whisper")
        return self.stt_backend

    def transcribe_audio(self, audio_path_or_array: Any) -> str:
        if not self.enabled:
            return ""
        if self.ensure_stt() == "unavailable":
            return ""
        try:
            segments, _info = self._whisper.transcribe(audio_path_or_array, beam_size=1)
            return " ".join(s.text.strip() for s in segments).strip()
        except Exception as e:
            self._log(f"Transcription error: {e}")
            return ""

    def ensure_tts(self) -> str:
        """Lazy-load Kokoro TTS, falling back to local pyttsx3 / SAPI."""
        if self.tts_backend != "unavailable":
            return self.tts_backend
        # 1) Kokoro pipeline (official kokoro package)
        try:
            from kokoro import KPipeline  # type: ignore
            self._kokoro = KPipeline(lang_code="a")
            self.tts_backend = "kokoro"
            self._log("TTS ready (Kokoro local neural voice).")
            return self.tts_backend
        except Exception:
            pass
        # 2) pyttsx3 local OS voice (Windows SAPI / macOS NSSpeech / espeak)
        try:
            import pyttsx3
            self._pyttsx = pyttsx3.init()
            self._pyttsx.setProperty("rate", 178)
            self.tts_backend = "pyttsx3-local"
            self._log("TTS ready (local pyttsx3/SAPI fallback; install kokoro for neural voice).")
            return self.tts_backend
        except Exception as e:
            self.tts_backend = "unavailable"
            self._log(f"No offline TTS available ({type(e).__name__}).")
            return self.tts_backend

    def speak(self, text: str, blocking: bool = False) -> None:
        if not self.enabled or not (text or "").strip():
            return
        clean = " ".join(text.strip().split())

        def _run():
            with self._lock:
                backend = self.ensure_tts()
                if self._on_audio_level:
                    self._on_audio_level(0.75)
                try:
                    if backend == "kokoro" and self._kokoro is not None:
                        import sounddevice as sd
                        import numpy as np
                        gen = self._kokoro(clean, voice=self.kokoro_voice, speed=1.05)
                        for _gs, _ps, audio in gen:
                            arr = np.asarray(audio, dtype=np.float32)
                            if self._on_audio_level:
                                self._on_audio_level(min(1.0, float(np.sqrt(np.mean(arr * arr))) * 4.0))
                            sd.play(arr, 24000)
                            sd.wait()
                    elif backend == "pyttsx3-local" and self._pyttsx is not None:
                        self._pyttsx.say(clean)
                        self._pyttsx.runAndWait()
                except Exception as e:
                    self._log(f"TTS playback error: {e}")
                finally:
                    if self._on_audio_level:
                        self._on_audio_level(0.0)

        if blocking:
            _run()
        else:
            threading.Thread(target=_run, name="ev-tts", daemon=True).start()


def generate_tactical_reply(prompt: str, context: str = "", ollama_url: str = "http://127.0.0.1:11434",
                            ollama_model: str = "llama3.2") -> str:
    """Generate a concise 1-2 sentence E.V. reply via Gemini Free Tier or local Ollama."""
    full_prompt = f"{EV_PERSONA_PROMPT}\n"
    if context:
        full_prompt += f"\nContext:\n{context[:1800]}\n"
    full_prompt += f"\nRequest: {prompt.strip()}"

    # 1) Gemini Free Tier
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        try:
            from memory.config_manager import get_gemini_key
            key = (get_gemini_key() or "").strip()
        except Exception:
            key = ""

    if key:
        try:
            from google import genai
            client = genai.Client(api_key=key)
            resp = client.models.generate_content(model="gemini-2.5-flash", contents=full_prompt)
            txt = (getattr(resp, "text", "") or "").strip()
            if txt:
                return _trim_tactical(txt)
        except Exception:
            pass

    # 2) Local Ollama fallback
    try:
        with httpx.Client(timeout=12.0) as client:
            r = client.post(
                f"{ollama_url.rstrip('/')}/api/generate",
                json={"model": ollama_model, "prompt": full_prompt, "stream": False},
            )
            if r.status_code == 200:
                txt = (r.json().get("response", "") or "").strip()
                if txt:
                    return _trim_tactical(txt)
    except Exception:
        pass

    return "Local LLM and Gemini key offline. Command logged locally; configure a key or start Ollama for generated replies."


def _trim_tactical(text: str, max_chars: int = 320) -> str:
    flat = " ".join((text or "").replace("\n", " ").split())
    if len(flat) <= max_chars:
        return flat
    return flat[:max_chars - 1].rsplit(" ", 1)[0] + "…"


class EvCore:
    """Central coordinator wiring E.V. voice, persona, memory, RAG, skills, & agents."""

    def __init__(
        self,
        hud=None,
        memory_store=None,
        rag_engine=None,
        skill_loader=None,
        skydive_agent=None,
        browser_agent=None,
        concierge_agent=None,
        system_monitor=None,
        scheduler=None,
        voice_engine: Optional[EvVoiceEngine] = None,
    ):
        self.hud = hud
        self.memory = memory_store
        self.rag = rag_engine
        self.skills = skill_loader
        self.skydive = skydive_agent
        self.browser = browser_agent
        self.concierge = concierge_agent
        self.monitor = system_monitor
        self.scheduler = scheduler
        self.voice = voice_engine or EvVoiceEngine(
            on_audio_level=(hud.set_audio_level if hud else None),
            on_log=(lambda tag, msg: hud.log(tag, msg, "#38BDF8") if hud else None),
        )

    def handle_command(self, text: str) -> str:
        """Route a user command across local subsystems and return a concise E.V. reply."""
        cmd = (text or "").strip()
        if not cmd:
            return "Awaiting command."
        low = cmd.lower()

        if self.memory:
            self.memory.log_event("ev_core", f"Command: {cmd}")
        if self.hud:
            self.hud.set_state("THINKING", cmd[:40])

        # 1) Social Media Draft Helper (local Markdown only — NO auto-posting)
        if any(p in low for p in ("draft a post", "draft post", "social caption", "instagram caption", "linkedin post")):
            reply = self._draft_social_post(cmd)
            self._finish_reply("DRAFT", reply)
            return reply

        # 2) Local RAG Knowledge Search
        if self.rag and any(p in low for p in ("search my notes", "search notes", "search knowledge", "from my files", "rag ")):
            query = re.sub(r"^(?:jarvis,?\s*)?(?:search\s+(?:my\s+)?(?:notes|knowledge|files)\s+(?:for)?|rag\s+)", "", cmd, flags=re.I).strip() or cmd
            hits = self.rag.query(query, top_k=3)
            if not hits:
                reply = f"No local matches found in knowledge/ for '{query}'."
            else:
                sources = ", ".join(dict.fromkeys(h["source"] for h in hits))
                snippet = hits[0]["chunk"][:180].replace("\n", " ")
                reply = f"Found {len(hits)} hit(s) in [{sources}]. Top match: {snippet}"
            self._finish_reply("RAG", reply)
            return reply

        # 3) System Status
        if self.monitor and any(p in low for p in ("system status", "cpu", "ram usage", "battery")):
            snap = self.monitor.get_snapshot(interval=0.05)
            win = f" Active: {snap.active_window}." if snap.active_window else ""
            reply = f"{snap.brief_line()}.{win}"
            self._finish_reply("SYS", reply)
            return reply

        # 4) Local Notes save / recall
        if self.memory and low.startswith(("note:", "remember:")):
            body = cmd.split(":", 1)[1].strip()
            saved = self.memory.add_note(title=body[:32], content=body, category="quick_note")
            reply = f"Saved locally to {saved['md_path']}."
            self._finish_reply("MEM", reply)
            return reply

        # 5) SKILL.md plugin triggers
        if self.skills:
            matched = self.skills.match_trigger(cmd)
            if matched is not None:
                reply = self.skills.execute_skill(matched.name, cmd, context={"memory": self.memory, "rag": self.rag})
                self._finish_reply(f"SKILL:{matched.name}", reply)
                return reply

        # 5.5) Real-World Concierge: Food (Zomato/Swiggy) & Cab (Uber/Ola/Rapido)
        if self.concierge and any(p in low for p in ("zomato", "swiggy", "order food", "order my favorite", "order my favourite")):
            provider = "zomato" if "zomato" in low else ("swiggy" if "swiggy" in low else "auto")
            dish = re.sub(r"(?i).*\border\b(?:\s+from\s+(?:zomato|swiggy))?\s*", "", cmd).strip()
            summary = self.concierge.order_food_sync(dish_query=dish, provider=provider)
            reply = (
                f"Staged {summary.item_or_tier} on {summary.provider} (~₹{summary.estimated_fare_inr}, "
                f"ETA {summary.eta}). Payment & Place Order locked — finish checkout manually."
            )
            self._finish_reply("FOOD", reply)
            return reply

        if self.concierge and any(p in low for p in ("uber", "ola", "rapido", "book a cab", "book cab", "book auto", "book bike", "ride to ")):
            tier = "bike" if "bike" in low else ("auto" if "auto" in low else "cab")
            provider = "uber" if "uber" in low else ("ola" if "ola" in low else ("rapido" if "rapido" in low else "auto"))
            m_to = re.search(r"(?i)\bto\s+(.+)$", cmd)
            dropoff = m_to.group(1).strip() if m_to else "station"
            summary = self.concierge.book_cab_sync(dropoff=dropoff, ride_tier=tier, provider=provider)
            reply = (
                f"Staged {summary.provider} {summary.item_or_tier} (~₹{summary.estimated_fare_inr}, "
                f"ETA {summary.eta}). Confirm Ride is Tier 3 locked — finish manually."
            )
            self._finish_reply("CAB", reply)
            return reply

        # 6) Browser Automation (`browser-use`)
        if self.browser and any(p in low for p in ("browse ", "open website", "research online", "summarize page")):
            reply = self.browser.run_task_sync(cmd)
            self._finish_reply("WEB", reply)
            return reply

        # 7) Skydive Vision / Computer-Use
        if self.skydive and any(p in low for p in ("skydive ", "look at screen", "click ", "on screen")):
            res = self.skydive.run_goal(cmd, max_steps=1)
            reply = res[0]["detail"] if res else "No Skydive action executed."
            self._finish_reply("SKYDIVE", reply)
            return reply

        # 8) Fallback tactical reply (Gemini Free Tier -> Ollama)
        ctx = ""
        if self.skills:
            active = [s.name for s in self.skills.list_skills() if s.enabled]
            if active:
                ctx = f"Active skills: {', '.join(active)}."
        reply = generate_tactical_reply(cmd, context=ctx)
        self._finish_reply("E.V.", reply)
        return reply

    def _draft_social_post(self, request: str) -> str:
        low = request.lower()
        platform = "linkedin" if "linkedin" in low else ("x" if "twitter" in low or " x " in low else "instagram")
        topic = re.sub(r"(?i)draft\s+(?:a\s+)?(?:social\s+)?(?:post|caption)\s*(?:for\s+\w+)?\s*(?:about|on)?", "", request).strip() or "project update"
        caption = generate_tactical_reply(
            f"Write a punchy {platform} caption (2 sentences, no fluff) about: {topic}",
        )
        if "offline" in caption.lower():
            caption = f"Shipping updates on {topic}. Local-first architecture, zero bloat, built to perform."
        tags = "#BuildInPublic #AI #LocalFirst #Python"
        if self.memory:
            draft = self.memory.save_social_draft(platform, topic, caption, tags)
            return f"Draft saved locally for manual approval: {draft['md_path']}"
        return f"[{platform.title()} Draft] {caption} {tags}"

    def _finish_reply(self, tag: str, reply: str) -> None:
        if self.hud:
            self.hud.log(tag, reply, "#00E5FF")
            self.hud.set_state("IDLE", reply[:46])
        if self.voice.enabled:
            self.voice.speak(reply, blocking=False)
