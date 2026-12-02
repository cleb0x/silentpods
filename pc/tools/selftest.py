"""End-to-end check of the PC side with a simulated iPhone. Run from the pc folder:

    python tools/selftest.py

Uses a temporary data folder and a spare port, so it never touches your real training data.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from silentpods import store  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="silentpods-test-"))
store.DIR, store.TAKES, store.SETTINGS = tmp, tmp / "takes.json", tmp / "settings.json"

import tkinter as tk  # noqa: E402

from fake_phone import WORDS, FakePhone  # noqa: E402
from silentpods.app import TAB_TRAIN, TAB_USE, App  # noqa: E402
from silentpods.network import SERVICE_TYPE, PhoneLink  # noqa: E402

PORT = 47899
WORDS_USED = ["yes", "no", "next", "back"]
failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def bonjour_visible(timeout: float = 6.0) -> bool:
    from zeroconf import ServiceBrowser, Zeroconf

    found = threading.Event()

    class L:
        def add_service(self, zc, type_, name):
            found.set()

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    ServiceBrowser(zc, SERVICE_TYPE, L())
    ok = found.wait(timeout)
    zc.close()
    return ok


def main() -> None:
    root = tk.Tk()
    root.withdraw()
    link = PhoneLink(port=PORT)
    app = App(root, link)
    app.settings["words"] = list(WORDS_USED)
    app.type_var.set(False)  # don't type into whatever window has focus during the test
    app.current_word = None
    app._pick_next_word()
    app._refresh_words()
    phone = FakePhone(port=PORT)
    result: dict = {}

    def script() -> None:
        time.sleep(1.5)
        result["connected"] = link.connected and link.streaming
        root.after(0, lambda: app.tabs.select(TAB_TRAIN))
        time.sleep(0.5)
        # Training: the app picks the word; the phone mouths whatever the PC prompts.
        for _ in range(len(WORDS_USED) * 5):
            word = app.current_word
            phone.mouth(word)
        time.sleep(0.5)
        result["prompts"] = [s.get("prompt", "") for s in phone.statuses]
        result["takes"] = {w: sum(t.word == w for t in app.takes) for w in WORDS_USED}
        # Using: phone button trigger, each word twice.
        root.after(0, lambda: (app.trigger_var.set("phone"), app.tabs.select(TAB_USE)))
        time.sleep(0.5)
        spoken = WORDS_USED * 2
        for w in spoken:
            phone.mouth(w)
        time.sleep(0.6)
        result["spoken"] = spoken
        result["transcript"] = app.transcript.get("1.0", "end").split()
        result["lasts"] = [s.get("last") for s in phone.statuses if s.get("last")]
        root.after(0, root.quit)

    threading.Thread(target=script, daemon=True).start()
    root.mainloop()

    check(result.get("connected", False), "PC receives the phone's hello and motion packets")
    check(any(p.startswith("Mouth: ") for p in result.get("prompts", [])), "phone receives the 'Mouth: <word>' prompt")
    takes = result.get("takes", {})
    check(all(n == 5 for n in takes.values()), f"5 takes saved per word via the phone button: {takes}")
    check(store.TAKES.exists(), "takes saved to disk")
    heard = result.get("transcript", [])
    right = sum(h == s for h, s in zip(heard, result.get("spoken", [])))
    print(f"     spoken: {result.get('spoken')}\n     heard:  {heard}")
    check(len(heard) == len(result.get("spoken", [])) and right >= len(heard) - 1,
          f"live recognition: {right}/{len(result.get('spoken', []))} right")
    check(len(result.get("lasts", [])) >= 1, "phone receives the recognised word")

    from silentpods.recognizer import evaluate

    ev = evaluate(app.takes, permutations=100, seed=1)
    check(ev is not None and ev.accuracy > 0.8 and ev.p_value < 0.05,
          f"Check accuracy: {ev.accuracy:.0%}, p={ev.p_value:.3f}" if ev else "Check accuracy ran")
    check(bonjour_visible(), "PC is visible on the network via Bonjour (_silentpods._udp)")

    phone.stop()
    app.close()
    print()
    print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
    os._exit(1 if failures else 0)


if __name__ == "__main__":
    main()
