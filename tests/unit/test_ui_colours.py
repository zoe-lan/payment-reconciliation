"""Screen colours: every Excel colour the engine writes has a softer tint on screen."""

from __future__ import annotations

import re
from pathlib import Path

from app import ui_colours

ENGINE = Path(__file__).resolve().parents[2] / "engine" / "recon"
NOT_FILLS = {"1F3864", "FFFFFF", "000000", "9C0006", "595959", "375623", "ABCDEF"}  # header, text colours


def _luminance(hex_colour: str) -> float:
    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _engine_fills() -> set[str]:
    found = set()
    for path in ENGINE.rglob("*.py"):
        found |= set(re.findall(r'"([0-9A-F]{6})"', path.read_text(encoding="utf-8")))
    return found - NOT_FILLS


def test_every_engine_fill_has_a_listed_soft_tint():
    fills = _engine_fills()
    assert {"FFFF00", "92D050", "FFC000", "D9D9D9", "FFC7CE"} <= fills
    assert fills <= set(ui_colours.SCREEN_FILL), fills - set(ui_colours.SCREEN_FILL)
    for excel in fills:
        screen = ui_colours.fill(excel)
        assert screen != excel and _luminance(screen) > _luminance(excel)


def test_tints_stay_distinct():
    tints = [ui_colours.fill(c) for c in ui_colours.SCREEN_FILL]
    assert len(set(tints)) == len(tints)


def test_unknown_and_invalid_colours():
    assert ui_colours.fill("336699") == "CCD9E6"  # blended with white
    assert ui_colours.fill(None) is None
    assert ui_colours.fill("not-a-colour") is None
    assert ui_colours.font("9C0006") == "9B2C35"
