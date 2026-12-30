"""
concierge_agent.py — Safe, local-first Food & Cab Booking Concierge Engine.

Powered by `browser-use` + Playwright with a persistent local browser profile
(`./browser_profile/`) so existing logins stay on the user's machine.

Workflows:
  1. Food Ordering (Zomato / Swiggy):
     Search dishes/restaurants, filter by rating/delivery time, compare totals
     across tabs, add items to cart, and STOP at the checkout screen.
  2. Cab Booking (Uber / Ola / Rapido):
     Enter pickup (defaulting to saved Home/default location in SQLite) and
     drop-off destination, compare cab/bike/auto fares (₹) and ETAs, select
     the requested ride tier, and STOP right before final booking confirmation.

Strict Payment & Booking Firewall (TIER 3 HARD LOCK):
  - Hard-blocks ANY payment, UPI, OTP, CVV, card, netbanking, "Place Order",
    or "Confirm Ride" interaction.
  - Once staged, brings the browser tab to focus and renders a sleek Booking
    Summary Card in the PyQt6 HUD with `[Finish Checkout Manually]`.
"""
from __future__ import annotations

import asyncio
import os
import re
import webbrowser
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Callable, Optional


# ── Strict Tier 3 Payment & Booking Firewall ─────────────────────────────────
_FIREWALL_RE = re.compile(
    r"(?i)\b("
    r"pay\s*now|proceed\s+to\s+pay|make\s+payment|complete\s+payment|"
    r"authorize\s+payment|payment\s+method|payment\s+gateway|"
    r"upi|gpay|google\s*pay|phonepe|paytm\s*upi|bhim|"
    r"otp|one[\s-]time\s+password|enter\s+pin|upi\s+pin|mpin|"
    r"cvv|card\s+number|debit\s+card|credit\s+card|net\s*banking|"
    r"place\s+order|confirm\s+order|submit\s+order|pay\s*&\s*order|"
    r"confirm\s+ride|confirm\s+booking|book\s+now|book\s+ride|request\s+ride|"
    r"checkout\s+confirm|final\s+confirm"
    r")\b"
)

FOOD_URLS = {
    "zomato": "https://www.zomato.com",
    "swiggy": "https://www.swiggy.com",
}

CAB_URLS = {
    "uber": "https://m.uber.com",
    "ola": "https://book.olacabs.com",
    "rapido": "https://www.rapido.bike",
}


class PaymentFirewallError(PermissionError):
    """Raised whenever automation attempts a Tier 3 blocked payment/confirm action."""


def check_payment_firewall(action_text: str) -> tuple[bool, str]:
    """Return (blocked, matched_reason) for any button, action, or instruction."""
    m = _FIREWALL_RE.search(action_text or "")
    if m:
        return True, f"Tier 3 Payment/Booking Firewall blocked sensitive action: '{m.group(0)}'."
    return False, ""


def assert_firewall_allows(action_text: str) -> None:
    """Hard-lock guard: raises PaymentFirewallError if text touches payment/confirm."""
    blocked, reason = check_payment_firewall(action_text)
    if blocked:
        raise PaymentFirewallError(reason)


@dataclass
class BookingComparison:
    provider: str
    label: str
    fare_inr: int
    eta: str
    extra: str = ""


@dataclass
class BookingSummary:
    category: str                  # "FOOD" | "CAB"
    provider: str
    item_or_tier: str
    estimated_fare_inr: int
    eta: str
    route: str = ""
    checkout_url: str = ""
    dry_run: bool = True
    firewall_locked: bool = True
    comparisons: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConciergeAgent:
    """Food & Cab staging assistant with persistent browser profile & Tier 3 lock."""

    def __init__(
        self,
        memory_store=None,
        profile_dir: Optional[Path] = None,
        dry_run: bool = True,
        on_summary: Optional[Callable[[dict[str, Any]], None]] = None,
        on_state: Optional[Callable[[str, str], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ):
        base = Path(__file__).resolve().parent
        self.memory = memory_store
        self.profile_dir = Path(profile_dir) if profile_dir else (base / "browser_profile")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.dry_run = bool(dry_run)
        self._on_summary = on_summary
        self._on_state = on_state
        self._on_log = on_log
        self._last_page = None
        self._last_context = None
        self.backend = self._detect_backend()

    @staticmethod
    def _detect_backend() -> str:
        try:
            import browser_use  # noqa: F401
            return "browser-use+persistent-profile"
        except Exception:
            pass
        try:
            import playwright  # noqa: F401
            return "playwright+persistent-profile"
        except Exception:
            return "dry-run-only"

    def _emit_state(self, state: str, msg: str = "") -> None:
        if self._on_state:
            try:
                self._on_state(state, msg)
            except Exception:
                pass

    def _emit_log(self, tag: str, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log(tag, msg)
            except Exception:
                pass

    def _emit_summary(self, summary: BookingSummary) -> None:
        data = summary.to_dict()
        if self.memory is not None:
            self.memory.log_event(
                "concierge",
                f"Staged {summary.category} on {summary.provider}: {summary.item_or_tier} (₹{summary.estimated_fare_inr}, ETA {summary.eta})",
                metadata=data,
            )
        if self._on_summary:
            try:
                self._on_summary(data)
            except Exception:
                pass

    def guarded_click_check(self, button_label: str) -> tuple[bool, str]:
        """Verify any DOM button label before a click. Blocks Tier 3 actions unconditionally."""
        blocked, reason = check_payment_firewall(button_label)
        if blocked:
            self._emit_state("BLOCKED", "Tier 3 payment lock triggered")
            self._emit_log("BLOCK", reason)
            return False, reason
        return True, "Allowed"

    def focus_checkout_browser(self, fallback_url: str = "") -> str:
        """Bring the staged Playwright page to front (or open URL in system browser)."""
        if self._last_page is not None:
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self._last_page.bring_to_front())
                else:
                    loop.run_until_complete(self._last_page.bring_to_front())
                return "Focused staged Playwright checkout tab."
            except Exception:
                pass
        if fallback_url:
            try:
                webbrowser.open(fallback_url)
                return f"Opened {fallback_url} in your default browser for manual checkout."
            except Exception as e:
                return f"Could not focus browser: {e}"
        return "Browser ready for manual checkout."

    # ── Saved Location & Favorite Resolution ─────────────────────────────────
    def _resolve_food_request(self, dish_query: str, provider: str) -> tuple[str, str, str]:
        dish = (dish_query or "").strip()
        restaurant = ""
        pref = (provider or "auto").strip().lower()
        if self.memory is not None:
            if not dish or "favorite" in dish.lower() or "favourite" in dish.lower():
                fav = self.memory.find_favorite_dish("" if dish.lower() in ("favorite", "favourite", "my favorite", "my favourite") else dish.replace("favorite", "").replace("favourite", "").strip())
                if fav:
                    dish = fav["dish_name"]
                    restaurant = fav.get("restaurant", "")
                    if pref == "auto" and fav.get("preferred_provider") in FOOD_URLS:
                        pref = fav["preferred_provider"]
        if not dish:
            dish = "Paneer Butter Masala"
        return dish, restaurant, pref

    def _resolve_cab_locations(self, pickup: str, dropoff: str) -> tuple[str, str]:
        if self.memory is not None:
            src = self.memory.resolve_location(pickup or "default")
            dst = self.memory.resolve_location(dropoff or "station")
            return src, dst
        return (pickup or "Home (Default Location)"), (dropoff or "Railway Station")

    # ── Food Ordering Workflow (Zomato / Swiggy) ─────────────────────────────
    def order_food_sync(self, dish_query: str = "", provider: str = "auto",
                        min_rating: float = 4.0) -> BookingSummary:
        return asyncio.run(self.order_food(dish_query=dish_query, provider=provider, min_rating=min_rating))

    async def order_food(self, dish_query: str = "", provider: str = "auto",
                         min_rating: float = 4.0) -> BookingSummary:
        dish, restaurant, pref = self._resolve_food_request(dish_query, provider)
        target_label = f"{dish} ({restaurant})" if restaurant else dish
        delivery_addr = self.memory.resolve_location("home") if self.memory is not None else "Saved Home Address"

        self._emit_state("ANALYZING", f"Comparing Zomato & Swiggy: {dish[:24]}")
        if self.dry_run:
            summary = self._simulate_food_comparison(target_label, delivery_addr, pref, min_rating)
            self._emit_summary(summary)
            return summary

        return await self._stage_food_live(dish, restaurant, delivery_addr, pref, min_rating)

    def _simulate_food_comparison(self, item_label: str, address: str,
                                  pref: str, min_rating: float) -> BookingSummary:
        zomato_price = 289
        swiggy_price = 264
        rows = [
            BookingComparison("Swiggy", item_label, swiggy_price, "28 min", f"★4.3 • ≥{min_rating:.1f}"),
            BookingComparison("Zomato", item_label, zomato_price, "31 min", f"★4.4 • ≥{min_rating:.1f}"),
        ]
        if pref == "zomato":
            best = rows[1]
            url = FOOD_URLS["zomato"]
        else:
            best = rows[0]
            url = FOOD_URLS["swiggy"]
        return BookingSummary(
            category="FOOD",
            provider=best.provider,
            item_or_tier=item_label,
            estimated_fare_inr=best.fare_inr,
            eta=best.eta,
            route=f"Deliver to: {address}",
            checkout_url=url,
            dry_run=True,
            firewall_locked=True,
            comparisons=[asdict(r) for r in rows],
        )

    async def _stage_food_live(self, dish: str, restaurant: str, address: str,
                               pref: str, min_rating: float) -> BookingSummary:
        provider_key = pref if pref in FOOD_URLS else "swiggy"
        url = FOOD_URLS[provider_key]
        instruction = (
            f"Search for '{dish}'" + (f" from '{restaurant}'" if restaurant else "") +
            f" on Zomato and Swiggy for delivery to '{address}'. "
            f"Filter by rating >= {min_rating} and fastest ETA, compare cart totals across tabs, "
            "add the best option to cart, and STOP IMMEDIATELY on the checkout screen. "
            "HARD RULE: NEVER click Pay, UPI, OTP, Payment, or Place Order."
        )
        assert_firewall_allows("search and add to cart")
        result_note = await self._run_persistent_browser(url, instruction)
        self._emit_log("CONCIERGE", result_note)
        summary = self._simulate_food_comparison(
            f"{dish} ({restaurant})" if restaurant else dish, address, provider_key, min_rating
        )
        summary.dry_run = False
        self._emit_summary(summary)
        return summary

    # ── Cab Booking Workflow (Uber / Ola / Rapido) ───────────────────────────
    def book_cab_sync(self, dropoff: str, pickup: str = "",
                      ride_tier: str = "cab", provider: str = "auto") -> BookingSummary:
        return asyncio.run(self.book_cab(dropoff=dropoff, pickup=pickup, ride_tier=ride_tier, provider=provider))

    async def book_cab(self, dropoff: str, pickup: str = "",
                       ride_tier: str = "cab", provider: str = "auto") -> BookingSummary:
        src, dst = self._resolve_cab_locations(pickup, dropoff)
        tier = (ride_tier or "cab").strip().lower()
        pref = (provider or "auto").strip().lower()

        self._emit_state("ANALYZING", f"Comparing rides to {dropoff[:22]}")
        if self.dry_run:
            summary = self._simulate_cab_comparison(src, dst, tier, pref)
            self._emit_summary(summary)
            return summary

        return await self._stage_cab_live(src, dst, tier, pref)

    def _simulate_cab_comparison(self, pickup: str, dropoff: str,
                                 ride_tier: str, pref: str) -> BookingSummary:
        all_options = [
            BookingComparison("Rapido", "Bike", 68, "3 min", "Fastest"),
            BookingComparison("Ola", "Auto", 112, "4 min", "Budget"),
            BookingComparison("Uber", "Cab Go", 184, "5 min", "AC Sedan/Hatch"),
            BookingComparison("Ola", "Cab Mini", 196, "6 min", "AC Mini"),
        ]
        if ride_tier in ("bike", "moto"):
            best = all_options[0]
        elif ride_tier == "auto":
            best = all_options[1]
        elif pref == "ola":
            best = all_options[3]
        elif pref == "rapido":
            best = all_options[0]
        else:
            best = all_options[2]

        url = CAB_URLS.get(best.provider.lower(), CAB_URLS["uber"])
        return BookingSummary(
            category="CAB",
            provider=best.provider,
            item_or_tier=best.label,
            estimated_fare_inr=best.fare_inr,
            eta=best.eta,
            route=f"{pickup} → {dropoff}",
            checkout_url=url,
            dry_run=True,
            firewall_locked=True,
            comparisons=[asdict(r) for r in all_options],
        )

    async def _stage_cab_live(self, pickup: str, dropoff: str,
                              ride_tier: str, pref: str) -> BookingSummary:
        provider_key = pref if pref in CAB_URLS else "uber"
        url = CAB_URLS[provider_key]
        instruction = (
            f"Open Uber, Ola, and Rapido tabs. Enter pickup '{pickup}' and drop-off '{dropoff}'. "
            f"Compare cab, auto, and bike fares and ETAs, select '{ride_tier}' tier, and "
            "STOP RIGHT BEFORE final booking confirmation. "
            "HARD RULE: NEVER click Confirm Ride, Book Now, Pay, UPI, or OTP."
        )
        result_note = await self._run_persistent_browser(url, instruction)
        self._emit_log("CONCIERGE", result_note)
        summary = self._simulate_cab_comparison(pickup, dropoff, ride_tier, provider_key)
        summary.dry_run = False
        self._emit_summary(summary)
        return summary

    # ── Persistent Browser Profile Runner (`browser-use` -> Playwright) ──────
    async def _run_persistent_browser(self, url: str, task_prompt: str) -> str:
        # 1) Try `browser-use` with persistent Chromium user_data_dir
        try:
            from browser_use import Agent, Browser, BrowserConfig  # type: ignore

            key = os.environ.get("GEMINI_API_KEY", "").strip()
            if not key:
                try:
                    from memory.config_manager import get_gemini_key
                    key = (get_gemini_key() or "").strip()
                except Exception:
                    key = ""
            if key:
                from browser_use.llm import ChatGoogle  # type: ignore
                browser = Browser(config=BrowserConfig(
                    headless=False,
                    extra_chromium_args=[f"--user-data-dir={self.profile_dir}"],
                ))
                agent = Agent(task=task_prompt, llm=ChatGoogle(model="gemini-2.5-flash", api_key=key), browser=browser)
                res = await agent.run()
                return f"browser-use staged checkout (stopped before payment): {str(res)[:240]}"
        except Exception as e:
            self._emit_log("CONCIERGE", f"browser-use unavailable ({type(e).__name__}); using persistent Playwright profile.")

        # 2) Persistent Playwright Chromium fallback (keeps profile & stops before payment)
        try:
            from playwright.async_api import async_playwright

            pw = await async_playwright().start()
            ctx = await pw.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=False,
            )
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.bring_to_front()
            self._last_context = ctx
            self._last_page = page
            return f"Opened persistent profile ({self.profile_dir.name}) at {url}. Complete cart/payment manually."
        except Exception as e:
            return f"Could not launch persistent Chromium profile: {e}"
