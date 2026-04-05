"""Bundled asciinema-player assets for offline embed."""

from pathlib import Path

_DIR = Path(__file__).parent

BUNDLED_VERSION = (_DIR / "VERSION").read_text(encoding="utf-8").strip()


def player_js() -> str:
    return (_DIR / "asciinema-player.min.js").read_text(encoding="utf-8")


def player_css() -> str:
    return (_DIR / "asciinema-player.css").read_text(encoding="utf-8")
