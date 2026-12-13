"""Screen colours.

The engine marks rows with the team's Excel colours (bright yellow, green, orange, grey, light red...). Those
stay unchanged in every Excel file the system produces. On screen each one is shown as a soft tint with the
same meaning, which is easier on the eyes over a working day.
"""

from __future__ import annotations

import re

# Excel fill -> screen fill (same meaning, softer tint)
SCREEN_FILL = {
    "FFFF00": "FFF4C2",  # yellow: fully used today / delete
    "92D050": "DFF0D3",  # green: pending review / to confirm
    "FFC000": "FDE5C3",  # orange: partly used
    "D9D9D9": "EDEFF2",  # grey: reconciled / collection account
    "BFBFBF": "E4E7EB",  # darker grey
    "FFC7CE": "FBE3E6",  # light red: unmatched / name mismatch / kept for review
    "DDEBF7": "E8F1FA",  # light blue: pending review, summary rows
    "9DC3E6": "DCEAF6",  # blue
    "FFF2CC": "FFF8E6",  # light yellow: manual
    "F8CBAD": "FBE7DB",  # peach: left out of payment
}
# Excel font -> screen font
SCREEN_FONT = {
    "9C0006": "9B2C35",  # dark red on light red
    "000000": "212529",  # body text colour
}
_HEX = re.compile(r"^[0-9A-Fa-f]{6}$")
_BLEND_WITH_WHITE = 0.75  # colours not in the table: three parts white, one part colour


def _soften(hex_colour: str) -> str:
    channels = [int(hex_colour[i : i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{round(c + (255 - c) * _BLEND_WITH_WHITE):02X}" for c in channels)


def fill(hex_colour: str | None) -> str | None:
    """Screen fill for an Excel fill colour (None stays None)."""
    if not hex_colour or not _HEX.match(hex_colour):
        return None
    key = hex_colour.upper()
    return SCREEN_FILL.get(key) or _soften(key)


def font(hex_colour: str | None) -> str | None:
    if not hex_colour or not _HEX.match(hex_colour):
        return None
    return SCREEN_FONT.get(hex_colour.upper(), hex_colour.upper())


# Chart segments: soft, but strong enough to read as a slice on a white card
CHART_FILL = {
    "Redemption": "8FB3D9",
    "Subscription": "8CCFB5",
    "Reconciled": "C5CAD1",
    "Rejected": "9AA1AA",
    "Matched - Pending Review": "9EC5E8",
    "Name Mismatch": "F2B8A0",
    "Unmatched": "EFA3A9",
    "Credit Not Received": "F5D08A",
    "Debit Not Realized": "C3B8EC",
    "Manual": "F3E3A6",
    "Manual - CPF/SRS": "F3E3A6",
    "Manual - Breakdown Dealer": "F3E3A6",
}
CHART_DEFAULT = "C5CAD1"


def chart_fill(label: str) -> str:
    return CHART_FILL.get(label, CHART_DEFAULT)
