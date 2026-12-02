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
    app.settings["takes_per_word"] = 5
    app.type_var.set(False)  # don't type into whatever window has focus during the test
    app.current_word = None
    app._pick_next_word()
    app._refresh_words()
    phone = FakePhone(port=PORT)
    result: dict = {"preds": []}
    from silentpods.recognizer import Model
    original_predict = Model.predict

    def spy(self, *a, **k):
        p = original_predict(self, *a, **k)
        result["preds"].append(p)
        return p

    Model.predict = spy

    def script() -> None:
        time.sleep(1.5)
        result["connected"] = link.connected and link.streaming
        root.after(0, lambda: app.tabs.select(TAB_TRAIN))
        time.sleep(0.5)
        # Training: the app picks the word; the phone mouths whatever the PC prompts.
        for _ in range((len(WORDS_USED) + 1) * 5):  # + the (mouth closed) class
            word = app.current_word
            phone.mouth(word)
        time.sleep(0.5)
        result["prompts"] = [s.get("prompt", "") for s in phone.statuses]
        result["takes"] = {w: sum(t.word == w for t in app.takes) for w in WORDS_USED + ["none"]}
        result["locs"] = {t.loc for t in app.takes}
        # Using: phone button trigger, each word twice.
        root.after(0, lambda: (app.trigger_var.set("phone"), app.tabs.select(TAB_USE)))
        time.sleep(0.5)
        spoken = WORDS_USED * 2
        for w in spoken:
            phone.mouth(w)
        time.sleep(0.6)
        result["spoken"] = spoken
        result["transcript"] = [w for w in app.transcript.get("1.0", "end").split() if w in WORDS]
        result["raw_transcript"] = app.transcript.get("1.0", "end").strip()
        result["lasts"] = [s.get("last") for s in phone.statuses if s.get("last")]
        root.after(0, root.quit)

    threading.Thread(target=script, daemon=True).start()
    root.mainloop()

    check(result.get("connected", False), "PC receives the phone's hello and motion packets")
    check(any(p.startswith("Mouth: ") for p in result.get("prompts", [])), "phone receives the 'Mouth: <word>' prompt")
    takes = result.get("takes", {})
    check(all(n == 5 for n in takes.values()), f"5 takes saved per phrase + (mouth closed) via the phone button: {takes}")
    check(result.get("locs") == {"left"}, f"takes remember which AirPod sent them: {result.get('locs')}")
    check(store.TAKES.exists(), "takes saved to disk")
    preds = result.get("preds", [])
    spoken = result.get("spoken", [])
    print("     spoken:", spoken)
    print("     heard: ", result.get("raw_transcript"))
    typed = [(s, p.word) for s, p in zip(spoken, preds) if p.accepted]
    check(len(preds) == len(spoken), f"every live take was recognised ({len(preds)}/{len(spoken)})")
    check(all(s == w for s, w in typed), f"no wrong phrase typed: {typed}")
    check(len(typed) >= 5, f"typed {len(typed)}/{len(spoken)} phrases confidently")
    check(len(result.get("lasts", [])) >= 1, "phone receives the recognised word")

    from silentpods.recognizer import evaluate

    ev = evaluate(app.takes)
    check(ev is not None and ev.accuracy > 0.8, f"self-test (leave one out): {ev.accuracy:.0%}" if ev else "self-test ran")
    print(chr(10).join("     " + l for l in ev.report().splitlines()[-6:]))
    shown = app.eval_text.get("1.0", "end")
    check("Correct on" in shown, "self-test score shows in the Train tab by itself")
    check(bonjour_visible(), "PC is visible on the network via Bonjour (_silentpods._udp)")

    phone.stop()
    app.close()
    print()
    print("ALL PASSED" if not failures else f"{len(failures)} FAILED")
    os._exit(1 if failures else 0)


if __name__ == "__main__":
    main()
