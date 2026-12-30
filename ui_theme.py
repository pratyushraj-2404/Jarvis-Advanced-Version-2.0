"""
ui_theme.py — Glassmorphism Spider-Man E.V. HUD design tokens & QSS helpers.

Provides translucent obsidian-glass surfaces, glowing 1px cyan borders,
state-reactive accent palettes, and reusable stylesheet builders for
hud_overlay.py. Zero external dependencies beyond PyQt6.
"""
from __future__ import annotations

from dataclasses import dataclass
from PyQt6.QtGui import QColor, QFont


# ── Base Glassmorphism Palette ───────────────────────────────────────────────
GLASS_BG_RGBA = "rgba(10, 14, 24, 215)"
GLASS_BG_DEEP_RGBA = "rgba(6, 10, 18, 232)"
GLASS_SURFACE_RGBA = "rgba(16, 24, 42, 200)"
GLASS_ELEVATED_RGBA = "rgba(22, 34, 58, 225)"
GLASS_TOOLTIP_RGBA = "rgba(8, 13, 23, 235)"

TEXT_PRIMARY = "#F0F6FC"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"

CYAN_PRIMARY = "#00E5FF"
CYAN_SOFT = "#38BDF8"
AMBER = "#F59E0B"
EMERALD = "#10B981"
VIOLET = "#A78BFA"
CORAL_RED = "#FF5252"
CORAL_SOFT = "#FB7185"

BORDER_SUBTLE = "rgba(56, 189, 248, 70)"
BORDER_CYAN = "rgba(0, 229, 255, 195)"

FONT_FAMILY = "Segoe UI, Inter, Helvetica Neue, Arial, sans-serif"
MONO_FAMILY = "Cascadia Code, Consolas, JetBrains Mono, monospace"


@dataclass(frozen=True)
class StatePalette:
    name: str
    accent: str
    glow: str
    badge_bg: str
    label: str


STATE_PALETTES: dict[str, StatePalette] = {
    "IDLE": StatePalette(
        name="IDLE",
        accent=CYAN_PRIMARY,
        glow="rgba(0, 229, 255, 120)",
        badge_bg="rgba(0, 229, 255, 38)",
        label="E.V. READY",
    ),
    "LISTENING": StatePalette(
        name="LISTENING",
        accent=CYAN_SOFT,
        glow="rgba(56, 189, 248, 150)",
        badge_bg="rgba(56, 189, 248, 46)",
        label="LISTENING",
    ),
    "ANALYZING": StatePalette(
        name="ANALYZING",
        accent=AMBER,
        glow="rgba(245, 158, 11, 145)",
        badge_bg="rgba(245, 158, 11, 44)",
        label="ANALYZING",
    ),
    "ACTING": StatePalette(
        name="ACTING",
        accent=EMERALD,
        glow="rgba(16, 185, 129, 145)",
        badge_bg="rgba(16, 185, 129, 44)",
        label="ACTING",
    ),
    "THINKING": StatePalette(
        name="THINKING",
        accent=VIOLET,
        glow="rgba(167, 139, 250, 145)",
        badge_bg="rgba(167, 139, 250, 44)",
        label="THINKING",
    ),
    "AWAITING_APPROVAL": StatePalette(
        name="AWAITING_APPROVAL",
        accent=CORAL_RED,
        glow="rgba(255, 82, 82, 165)",
        badge_bg="rgba(255, 82, 82, 48)",
        label="APPROVAL REQ",
    ),
    "BLOCKED": StatePalette(
        name="BLOCKED",
        accent=CORAL_SOFT,
        glow="rgba(251, 113, 133, 175)",
        badge_bg="rgba(251, 113, 133, 52)",
        label="BLOCKED",
    ),
}


def get_state_palette(state: str) -> StatePalette:
    """Resolve any state label (case-insensitive) to its StatePalette."""
    key = (state or "IDLE").strip().upper().replace(" ", "_")
    if key == "AWAITING":
        key = "AWAITING_APPROVAL"
    if key == "SPEAKING":
        key = "LISTENING"
    if key == "SLEEPING":
        key = "IDLE"
    return STATE_PALETTES.get(key, STATE_PALETTES["IDLE"])


def hex_to_qcolor(hex_color: str, alpha: int = 255) -> QColor:
    c = QColor(hex_color)
    c.setAlpha(max(0, min(255, alpha)))
    return c


def ev_font(size: int = 10, bold: bool = False, mono: bool = False) -> QFont:
    fam = "Cascadia Code" if mono else "Segoe UI"
    f = QFont(fam, size)
    f.setStyleHint(QFont.StyleHint.Monospace if mono else QFont.StyleHint.SansSerif)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return f


def pill_stylesheet(accent_hex: str = CYAN_PRIMARY, radius: int = 24) -> str:
    return f"""
        QFrame#evPill {{
            background-color: {GLASS_BG_RGBA};
            border: 1px solid {accent_hex};
            border-radius: {radius}px;
        }}
        QLabel {{
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            background: transparent;
            border: none;
        }}
    """


def drawer_stylesheet(accent_hex: str = CYAN_PRIMARY) -> str:
    return f"""
        QFrame#evDrawer {{
            background-color: {GLASS_BG_RGBA};
            border: 1px solid {accent_hex};
            border-radius: 18px;
        }}
        QFrame#evSubPanel {{
            background-color: {GLASS_SURFACE_RGBA};
            border: 1px solid {BORDER_SUBTLE};
            border-radius: 12px;
        }}
        QLabel {{
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            background: transparent;
            border: none;
        }}
        QTextEdit#evFeed {{
            background-color: rgba(6, 10, 18, 200);
            border: 1px solid rgba(56, 189, 248, 55);
            border-radius: 10px;
            color: {TEXT_PRIMARY};
            font-family: {MONO_FAMILY};
            font-size: 11px;
            padding: 8px;
            selection-background-color: rgba(0, 229, 255, 90);
        }}
        QLineEdit#evInput {{
            background-color: rgba(8, 13, 24, 225);
            border: 1px solid rgba(56, 189, 248, 110);
            border-radius: 10px;
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            font-size: 12px;
            padding: 6px 10px;
        }}
        QLineEdit#evInput:focus {{
            border: 1px solid {CYAN_PRIMARY};
        }}
        QPushButton {{
            background-color: rgba(16, 28, 48, 210);
            color: {TEXT_PRIMARY};
            border: 1px solid rgba(56, 189, 248, 110);
            border-radius: 9px;
            font-family: {FONT_FAMILY};
            font-size: 11px;
            font-weight: 600;
            padding: 5px 10px;
        }}
        QPushButton:hover {{
            background-color: rgba(0, 229, 255, 42);
            border: 1px solid {CYAN_PRIMARY};
        }}
        QPushButton:pressed {{
            background-color: rgba(0, 229, 255, 72);
        }}
        QPushButton#evAccentBtn {{
            background-color: rgba(0, 229, 255, 40);
            border: 1px solid {CYAN_PRIMARY};
            color: {CYAN_PRIMARY};
        }}
        QPushButton#evKillBadge {{
            background-color: rgba(255, 82, 82, 38);
            border: 1px solid {CORAL_RED};
            color: #FF8A80;
            border-radius: 9px;
            font-weight: 700;
            font-size: 10px;
            padding: 3px 8px;
        }}
        QPushButton#evKillBadge:hover {{
            background-color: rgba(255, 82, 82, 75);
        }}
        QPushButton#evApproveBtn {{
            background-color: rgba(16, 185, 129, 55);
            border: 1px solid {EMERALD};
            color: #6EE7B7;
            font-weight: 700;
            padding: 6px 14px;
        }}
        QPushButton#evApproveBtn:hover {{
            background-color: rgba(16, 185, 129, 100);
        }}
        QPushButton#evDenyBtn {{
            background-color: rgba(255, 82, 82, 55);
            border: 1px solid {CORAL_RED};
            color: #FCA5A5;
            font-weight: 700;
            padding: 6px 14px;
        }}
        QPushButton#evDenyBtn:hover {{
            background-color: rgba(255, 82, 82, 100);
        }}
        QScrollArea {{
            background: transparent;
            border: none;
        }}
        QScrollBar:vertical {{
            background: rgba(10, 14, 24, 90);
            width: 6px;
            margin: 2px;
            border-radius: 3px;
        }}
        QScrollBar::handle:vertical {{
            background: rgba(0, 229, 255, 110);
            border-radius: 3px;
            min-height: 20px;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
    """


def chip_button_css(accent_hex: str = CYAN_PRIMARY) -> str:
    return f"""
        QPushButton {{
            background-color: rgba(12, 20, 36, 220);
            color: {TEXT_PRIMARY};
            border: 1px solid {accent_hex};
            border-radius: 10px;
            font-family: {FONT_FAMILY};
            font-size: 10px;
            font-weight: 600;
            padding: 3px 9px;
        }}
        QPushButton:hover {{
            background-color: rgba(0, 229, 255, 55);
        }}
    """


def toast_stylesheet(accent_hex: str = CYAN_PRIMARY) -> str:
    return f"""
        QFrame#evToast {{
            background-color: {GLASS_BG_DEEP_RGBA};
            border: 1px solid {accent_hex};
            border-radius: 14px;
        }}
        QLabel {{
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            background: transparent;
            border: none;
        }}
    """


def approval_card_stylesheet() -> str:
    return f"""
        QFrame#evApprovalCard {{
            background-color: {GLASS_BG_DEEP_RGBA};
            border: 1px solid {CORAL_RED};
            border-radius: 16px;
        }}
        QLabel {{
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            background: transparent;
            border: none;
        }}
        QPushButton#evApproveBtn {{
            background-color: rgba(16, 185, 129, 60);
            border: 1px solid {EMERALD};
            border-radius: 10px;
            color: #6EE7B7;
            font-weight: 700;
            font-size: 11px;
            padding: 6px 14px;
        }}
        QPushButton#evApproveBtn:hover {{
            background-color: rgba(16, 185, 129, 105);
        }}
        QPushButton#evDenyBtn {{
            background-color: rgba(255, 82, 82, 60);
            border: 1px solid {CORAL_RED};
            border-radius: 10px;
            color: #FCA5A5;
            font-weight: 700;
            font-size: 11px;
            padding: 6px 14px;
        }}
        QPushButton#evDenyBtn:hover {{
            background-color: rgba(255, 82, 82, 105);
        }}
    """


def booking_card_stylesheet() -> str:
    return f"""
        QFrame#evBookingCard {{
            background-color: {GLASS_BG_DEEP_RGBA};
            border: 1px solid {EMERALD};
            border-radius: 16px;
        }}
        QFrame#evBookingLockStrip {{
            background-color: rgba(255, 82, 82, 34);
            border: 1px solid {CORAL_RED};
            border-radius: 8px;
        }}
        QFrame#evBookingComparison {{
            background-color: rgba(16, 24, 42, 195);
            border: 1px solid {BORDER_SUBTLE};
            border-radius: 10px;
        }}
        QLabel {{
            color: {TEXT_PRIMARY};
            font-family: {FONT_FAMILY};
            background: transparent;
            border: none;
        }}
        QPushButton#evCheckoutBtn {{
            background-color: rgba(16, 185, 129, 68);
            border: 1px solid {EMERALD};
            border-radius: 10px;
            color: #6EE7B7;
            font-weight: 700;
            font-size: 11px;
            padding: 7px 14px;
        }}
        QPushButton#evCheckoutBtn:hover {{
            background-color: rgba(16, 185, 129, 115);
        }}
        QPushButton#evDismissBtn {{
            background-color: rgba(30, 41, 59, 200);
            border: 1px solid rgba(148, 163, 184, 110);
            border-radius: 10px;
            color: {TEXT_SECONDARY};
            font-size: 11px;
            padding: 7px 12px;
        }}
        QPushButton#evDismissBtn:hover {{
            border: 1px solid {CYAN_SOFT};
            color: {TEXT_PRIMARY};
        }}
    """
