"""Where SilentPods keeps your training takes and settings: the SilentPods folder in %APPDATA%."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .recognizer import Take

DIR = Path(os.environ.get("APPDATA", Path.home())) / "SilentPods"
TAKES = DIR / "takes.json"
SETTINGS = DIR / "settings.json"

DEFAULT_SETTINGS = {
    "words": ["yes please", "no thank you", "next one", "go back", "play my music", "stop"],
    "outputs": {},  # phrase -> text to type instead of the phrase itself
    "takes_per_word": 15,
    "type_words": True,
    "trigger": "hotkey",  # hotkey | phone | auto
    "hotkey": "Right Ctrl",
    "threshold": 0.5,
}


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def load_takes() -> list[Take]:
    try:
        return [Take.from_dict(d) for d in json.loads(TAKES.read_text(encoding="utf-8"))]
    except (FileNotFoundError, ValueError, KeyError):
        return []


def save_takes(takes: list[Take]) -> None:
    _write(TAKES, [t.to_dict() for t in takes])


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return s
    if "threshold" not in saved:  # settings from the first version: 5 takes was its default, 15 works better
        saved.pop("strictness", None)
        if saved.get("takes_per_word") == 5:
            saved["takes_per_word"] = 15
    s.update(saved)
    s["outputs"] = dict(s.get("outputs") or {})
    return s


def save_settings(s: dict) -> None:
    _write(SETTINGS, s)
