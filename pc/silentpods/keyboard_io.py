"""Typing recognised words into the active window, and a global hold-to-mouth hotkey."""

from __future__ import annotations

from typing import Callable

try:
    from pynput import keyboard as _kb
except Exception:  # noqa: BLE001 - pynput missing or unusable: SilentPods still works without typing
    _kb = None

HOTKEYS = {
    "Right Ctrl": "ctrl_r",
    "Right Alt": "alt_r",
    "Right Shift": "shift_r",
    "F8": "f8",
    "F9": "f9",
    "Pause": "pause",
}

available = _kb is not None


SPECIAL = {"{enter}": "enter", "{tab}": "tab", "{backspace}": "backspace", "{space}": "space"}


def type_text(text: str) -> bool:
    """Types text; {enter}, {tab}, {backspace} and {space} press those keys."""
    if _kb is None:
        return False
    import re

    kb = _kb.Controller()
    for part in re.split(r"(\{\w+\})", text):
        key = SPECIAL.get(part.lower())
        if key:
            k = getattr(_kb.Key, key)
            kb.press(k)
            kb.release(k)
        elif part:
            kb.type(part)
    return True


class HoldKey:
    """Calls on_down/on_up (from a background thread) while the chosen key is held, in any app."""

    def __init__(self, on_down: Callable[[], None], on_up: Callable[[], None]) -> None:
        self.on_down, self.on_up = on_down, on_up
        self.key_name = "Right Ctrl"
        self.enabled = False
        self._down = False
        self._listener = None
        if _kb is not None:
            self._listener = _kb.Listener(on_press=self._press, on_release=self._release)
            self._listener.daemon = True
            self._listener.start()

    def _matches(self, key) -> bool:
        target = getattr(_kb.Key, HOTKEYS.get(self.key_name, "ctrl_r"), None)
        return key == target

    def _press(self, key) -> None:
        if self.enabled and not self._down and self._matches(key):
            self._down = True
            self.on_down()

    def _release(self, key) -> None:
        if self._down and self._matches(key):
            self._down = False
            self.on_up()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
