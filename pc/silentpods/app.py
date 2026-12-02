"""SilentPods for Windows: connect the iPhone, train your phrases, then mouth them to type.

Training follows Spiro-12/silent-speech: prompted sessions, about 15 takes of every phrase plus a
"mouth closed" class, push to talk with 0.3 s of padding, and a self-test score that updates as you go."""

from __future__ import annotations

import queue
import random
import sys
import threading
import time
import tkinter as tk
from collections import Counter
from tkinter import messagebox, ttk

from . import keyboard_io, store
from .network import PhoneLink
from .recognizer import NONE, Model, Segmenter, SelfTest, Take

TAB_CONNECT, TAB_TRAIN, TAB_USE = 0, 1, 2
GREEN, ORANGE, GREY, RED = "#1f9d55", "#d97706", "#6b7280", "#dc2626"
NONE_NAME = "(mouth closed)"

TIPS = (
    "How to record so it works (from Spiro-12/silent-speech):\n"
    "•  Wear ONE AirPod, always in the same ear.\n"
    "•  Keep your head still. Rest it against a chair if you can.\n"
    "•  Mouth clearly and a bit bigger than normal, no sound, the same way every time.\n"
    "•  Press a moment before you start and let go a moment after you finish.\n"
    "•  For (mouth closed): mouth closed and still. No nods, no swallows.\n"
    "•  Phrases beat single words: the AirPods feel your jaw's rhythm, so phrases with different numbers "
    "of syllables are easiest to tell apart.\n"
    "•  Between sessions take the AirPod out and put it back. More sessions help the most."
)


def display(word: str) -> str:
    return NONE_NAME if word == NONE else word


class App:
    def __init__(self, root: tk.Tk, link: PhoneLink) -> None:
        self.root = root
        self.link = link
        self.settings = store.load_settings()
        self.takes: list[Take] = store.load_takes()
        self.seg = Segmenter(self._on_segment)
        self.ui_events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.hold = keyboard_io.HoldKey(lambda: self.ui_events.put(("key", True)),
                                        lambda: self.ui_events.put(("key", False)))
        self.model: Model | None = None
        self._model_lock = threading.Lock()
        self.current_word: str | None = None
        self._last_prompted: str | None = None
        self.session = Counter()
        self._selftest = SelfTest()
        self._selftest_running = False
        self._selftest_dirty = False
        self._rate_count = 0
        self._rate = 0
        self._rate_t = time.monotonic()
        self._last_status_t = 0.0

        root.title("SilentPods")
        root.geometry("900x680")
        root.minsize(760, 600)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._pick_next_word()
        self._refresh_words()
        self._apply_trigger()
        self._run_selftest()
        root.after(20, self._pump)

    # ================================================================================ helpers

    @property
    def classes(self) -> list[str]:
        return list(self.settings["words"]) + [NONE]

    def _usable_takes(self) -> list[Take]:
        allowed = set(self.classes)
        return [t for t in self.takes if t.word in allowed]

    def _takes_changed(self) -> None:
        store.save_takes(self.takes)
        with self._model_lock:
            self.model = None
        self._refresh_words()
        self._run_selftest()

    # ===================================================================================== UI

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Big.TLabel", font=("Segoe UI", 24, "bold"))
        style.configure("H.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Status.TLabel", font=("Segoe UI", 11))

        top = ttk.Frame(self.root, padding=(12, 10, 12, 4))
        top.pack(fill="x")
        self.dot = tk.Canvas(top, width=16, height=16, highlightthickness=0)
        self.dot.pack(side="left")
        self.dot_id = self.dot.create_oval(2, 2, 14, 14, fill=ORANGE, outline="")
        self.status = ttk.Label(top, text="", style="Status.TLabel")
        self.status.pack(side="left", padx=8)
        self.meter = tk.Canvas(top, width=160, height=14, bg="#e5e7eb", highlightthickness=0)
        self.meter.pack(side="right")
        self.meter_bar = self.meter.create_rectangle(0, 0, 0, 14, fill="#6366f1", outline="")
        self.meter_thr = self.meter.create_line(0, 0, 0, 14, fill="#ef4444", width=2, state="hidden")
        ttk.Label(top, text="movement", foreground=GREY).pack(side="right", padx=6)

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.tabs.add(self._build_connect(), text="  1. Connect  ")
        self.tabs.add(self._build_train(), text="  2. Train  ")
        self.tabs.add(self._build_use(), text="  3. Use  ")
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self._on_tab())

        self.root.bind("<KeyPress-space>", self._space_down)
        self.root.bind("<KeyRelease-space>", self._space_up)

    def _build_connect(self) -> ttk.Frame:
        f = ttk.Frame(self.tabs, padding=16)
        self.connect_title = ttk.Label(f, text="", style="Big.TLabel")
        self.connect_title.pack(anchor="w")
        steps = (
            "1.  Connect your iPhone and this PC to the same Wi-Fi.\n"
            "2.  Put ONE AirPod in (connected to the iPhone) and open the SilentPods app.\n"
            "3.  It should find this PC by itself within a few seconds.\n\n"
            "Not finding it? Open the iPhone Camera and point it at this code, then tap the banner:"
        )
        ttk.Label(f, text=steps, justify="left", font=("Segoe UI", 11)).pack(anchor="w", pady=(10, 8))
        row = ttk.Frame(f)
        row.pack(anchor="w")
        self.qr = tk.Canvas(row, width=190, height=190, bg="white", highlightthickness=0)
        self.qr.pack(side="left")
        self._draw_qr()
        info = ttk.Frame(row, padding=(16, 0))
        info.pack(side="left", anchor="n")
        ttk.Label(info, text="Or type this address in the app\n(Connection settings):", justify="left").pack(anchor="w")
        ttk.Label(info, text=self.link.ip, font=("Segoe UI", 22, "bold")).pack(anchor="w", pady=4)
        self.discovery_note = ttk.Label(info, text="", foreground=GREY, wraplength=380, justify="left")
        self.discovery_note.pack(anchor="w", pady=(8, 0))
        ttk.Label(
            f, foreground=GREY, wraplength=820, justify="left",
            text="If Windows asked about the firewall when SilentPods started, click Allow. If the phone still "
                 "can't connect, allow pythonw.exe in Windows Security › Firewall › Allow an app.",
        ).pack(anchor="w", pady=(16, 0))
        return f

    def _draw_qr(self) -> None:
        try:
            import qrcode
        except ImportError:
            self.qr.create_text(95, 95, text="(QR needs the\nqrcode package)", justify="center")
            return
        q = qrcode.QRCode(border=2, box_size=1)
        q.add_data(self.link.qr_url)
        q.make(fit=True)
        m = q.get_matrix()
        cell = 190 / len(m)
        for y, line in enumerate(m):
            for x, on in enumerate(line):
                if on:
                    self.qr.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell,
                                             fill="black", outline="black")

    def _build_train(self) -> ttk.Frame:
        f = ttk.Frame(self.tabs, padding=12)
        left = ttk.Frame(f)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="Your phrases", style="H.TLabel").pack(anchor="w")
        self.word_list = tk.Listbox(left, width=34, height=12, font=("Segoe UI", 10), activestyle="none",
                                    exportselection=False)
        self.word_list.pack(fill="y", expand=True, pady=4)
        self.word_list.bind("<<ListboxSelect>>", self._on_word_click)
        add = ttk.Frame(left)
        add.pack(fill="x")
        ttk.Label(add, text="Mouth:").grid(row=0, column=0, sticky="w")
        self.new_word = ttk.Entry(add)
        self.new_word.grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Label(add, text="Types:").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.new_output = ttk.Entry(add)
        self.new_output.grid(row=1, column=1, sticky="ew", padx=4, pady=(4, 0))
        ttk.Button(add, text="Add", command=self._add_word, width=6).grid(row=0, column=2, rowspan=2, sticky="ns")
        add.columnconfigure(1, weight=1)
        self.new_word.bind("<Return>", lambda e: self._add_word())
        self.new_output.bind("<Return>", lambda e: self._add_word())
        ttk.Label(left, text="Types: optional. Leave empty to type the phrase.\n{enter}, {tab}, {backspace} press keys.",
                  foreground=GREY, font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 4))
        btns = ttk.Frame(left)
        btns.pack(fill="x")
        ttk.Button(btns, text="Edit list…", command=self._edit_list).pack(side="left", fill="x", expand=True)
        ttk.Button(btns, text="Remove selected", command=self._remove_word).pack(side="left", fill="x", expand=True,
                                                                               padx=(4, 0))
        ttk.Button(left, text="Undo last take", command=self._undo_take).pack(fill="x", pady=(4, 0))
        ttk.Button(left, text="Delete all takes…", command=self._delete_all).pack(fill="x", pady=(4, 0))

        right = ttk.Frame(f, padding=(18, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)
        self.prompt = ttk.Label(right, text="", style="Big.TLabel", wraplength=520)
        self.prompt.pack(anchor="w")
        ttk.Label(
            right, wraplength=520, justify="left", font=("Segoe UI", 10),
            text="Hold SPACE (this window active) or the big button on the iPhone, mouth the phrase with no "
                 "sound, then let go. The iPhone shows the phrase too.",
        ).pack(anchor="w", pady=(4, 2))
        self.train_feedback = ttk.Label(right, text="", font=("Segoe UI", 11, "bold"))
        self.train_feedback.pack(anchor="w", pady=(2, 6))

        sess = ttk.Frame(right)
        sess.pack(fill="x")
        self.session_label = ttk.Label(sess, text="")
        self.session_label.pack(side="left")
        ttk.Button(sess, text="Start next session", command=self._next_session).pack(side="right")
        self.session_bar = ttk.Progressbar(right, maximum=1.0)
        self.session_bar.pack(fill="x", pady=(4, 10))

        ttk.Label(right, text="How well it knows your phrases", style="H.TLabel").pack(anchor="w")
        self.eval_text = tk.Text(right, height=9, wrap="word", font=("Segoe UI", 10), relief="flat",
                                 bg=self.root.cget("bg"))
        self.eval_text.pack(fill="both", expand=True, pady=(2, 6))
        self._set_eval_text("Record a few takes of every phrase and the score appears here.")
        ttk.Label(right, text=TIPS, foreground=GREY, wraplength=520, justify="left",
                  font=("Segoe UI", 9)).pack(anchor="w")
        return f

    def _build_use(self) -> ttk.Frame:
        f = ttk.Frame(self.tabs, padding=12)
        self.type_var = tk.BooleanVar(value=self.settings["type_words"])
        cb = ttk.Checkbutton(f, text="Type recognised phrases into the window I'm using", variable=self.type_var,
                             command=self._save_settings)
        cb.pack(anchor="w")
        if not keyboard_io.available:
            cb.state(["disabled"])
            self.type_var.set(False)

        ttk.Label(f, text="How to start a phrase", style="H.TLabel").pack(anchor="w", pady=(14, 2))
        self.trigger_var = tk.StringVar(value=self.settings["trigger"])
        r1 = ttk.Frame(f)
        r1.pack(anchor="w", fill="x")
        ttk.Radiobutton(r1, text="Hold this key while mouthing (works in any app):", value="hotkey",
                        variable=self.trigger_var, command=self._apply_trigger).pack(side="left")
        self.hotkey_var = tk.StringVar(value=self.settings["hotkey"])
        hk = ttk.Combobox(r1, values=list(keyboard_io.HOTKEYS), textvariable=self.hotkey_var, width=12,
                          state="readonly")
        hk.pack(side="left", padx=6)
        hk.bind("<<ComboboxSelected>>", lambda e: self._apply_trigger())
        ttk.Radiobutton(f, text="Hold the big button on the iPhone", value="phone", variable=self.trigger_var,
                        command=self._apply_trigger).pack(anchor="w", pady=2)
        r3 = ttk.Frame(f)
        r3.pack(anchor="w", fill="x")
        ttk.Radiobutton(r3, text="Automatic: just mouth (experimental; calibrate first, keep still 2 s)",
                        value="auto", variable=self.trigger_var, command=self._apply_trigger).pack(side="left")
        ttk.Button(r3, text="Calibrate", command=self._calibrate).pack(side="left", padx=6)

        sr = ttk.Frame(f)
        sr.pack(anchor="w", fill="x", pady=(14, 0))
        ttk.Label(sr, text="How sure before typing:").pack(side="left")
        self.thr_var = tk.DoubleVar(value=self.settings["threshold"])
        self.thr_label = ttk.Label(sr, text="", width=5)
        ttk.Scale(sr, from_=0.3, to=0.95, variable=self.thr_var, length=220,
                  command=lambda v: self._on_threshold()).pack(side="left", padx=6)
        self.thr_label.pack(side="left")
        ttk.Label(sr, text="higher = fewer wrong phrases, more 'not sure'", foreground=GREY).pack(side="left")
        self._on_threshold()

        head = ttk.Frame(f)
        head.pack(fill="x", pady=(14, 2))
        ttk.Label(head, text="What it heard", style="H.TLabel").pack(side="left")
        ttk.Button(head, text="Clear", command=self._clear_transcript).pack(side="right")
        self.use_hint = ttk.Label(f, text="", foreground=GREY)
        self.use_hint.pack(anchor="w")
        self.transcript = tk.Text(f, height=10, wrap="word", font=("Segoe UI", 15))
        self.transcript.pack(fill="both", expand=True, pady=(4, 0))
        self.transcript.tag_configure("unsure", foreground="#9ca3af", font=("Segoe UI", 11, "italic"))
        self.transcript.tag_configure("conf", foreground="#9ca3af", font=("Segoe UI", 9))
        self.transcript.configure(state="disabled")
        return f

    # ============================================================================ state & loop

    @property
    def mode(self) -> int:
        try:
            return self.tabs.index(self.tabs.select())
        except tk.TclError:
            return TAB_CONNECT

    def _pump(self) -> None:
        try:
            for _ in range(2000):
                kind, value = self.link.events.get_nowait()
                if kind == "m":
                    self._rate_count += 1
                    self.seg.feed(value)
                elif kind == "hold":
                    self._hold(bool(value), source="phone")
        except queue.Empty:
            pass
        try:
            while True:
                kind, value = self.ui_events.get_nowait()
                if kind == "key":
                    self._hold(bool(value), source="hotkey")
        except queue.Empty:
            pass

        now = time.monotonic()
        if now - self._rate_t >= 1.0:
            self._rate, self._rate_count, self._rate_t = self._rate_count, 0, now
        if now - self._last_status_t > 0.25:
            self._last_status_t = now
            self._update_status()
        self._update_meter()
        self.root.after(20, self._pump)

    def _hold(self, down: bool, source: str) -> None:
        mode = self.mode
        if mode == TAB_CONNECT:
            return
        if mode == TAB_USE and source == "hotkey" and self.trigger_var.get() != "hotkey":
            return
        if down:
            if not self.link.streaming:
                self._flash("No AirPods motion yet. Check the iPhone app.", ORANGE)
                return
            if mode == TAB_TRAIN and not self.current_word:
                self._flash("Add a phrase first.", ORANGE)
                return
            self.seg.begin()
        else:
            self.seg.end()

    def _space_down(self, event) -> str | None:
        if self.mode != TAB_TRAIN or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text)):
            return None
        self._hold(True, source="space")
        return "break"

    def _space_up(self, event) -> str | None:
        if self.mode != TAB_TRAIN or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text)):
            return None
        self._hold(False, source="space")
        return "break"

    def _on_tab(self) -> None:
        self.seg.cancel()
        self._apply_trigger()
        self._push_phone_status()
        if self.mode == TAB_USE:
            self._prepare_model()

    def _update_status(self) -> None:
        link = self.link
        if not link.connected:
            text, color, title = "Waiting for the iPhone app…", ORANGE, "Waiting for your iPhone"
        elif not link.streaming:
            text, color = f"{link.phone_name} connected · no AirPods motion yet", ORANGE
            title = "iPhone connected: put an AirPod in"
        else:
            bud = {"left": " · sensor: left AirPod", "right": " · sensor: right AirPod"}.get(link.loc, "")
            text, color = f"{link.phone_name} · AirPods {self._rate} readings/s{bud}", GREEN
            title = "Connected. Go to 2. Train"
        if self.seg.calibrating:
            text += " · calibrating, keep still…"
        elif self.seg.capturing:
            text += " · recording…"
        self.status.configure(text=text)
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.connect_title.configure(text=title)
        self.discovery_note.configure(text=link.discovery_error or "Automatic discovery is on (Bonjour).")
        self._push_phone_status()
        if self.mode == TAB_USE:
            self.use_hint.configure(text=self._use_hint())

    def _use_hint(self) -> str:
        if len({t.word for t in self._usable_takes()}) < 2:
            return "Train your phrases in tab 2 first."
        trig = self.trigger_var.get()
        if trig == "hotkey":
            return f"Hold {self.hotkey_var.get()} while you mouth a phrase, in any app."
        if trig == "phone":
            return "Hold the big button on the iPhone while you mouth a phrase."
        if self.seg.noise_floor is None:
            return "Press Calibrate and keep still for 2 seconds."
        return "Just mouth phrases. Pause briefly between them."

    def _update_meter(self) -> None:
        thr = self.seg.threshold
        top = max((thr or 0) * 2, 2.0)
        w = min(self.seg.level / top, 1.0) * 160
        self.meter.coords(self.meter_bar, 0, 0, w, 14)
        self.meter.itemconfigure(self.meter_bar, fill="#ef4444" if self.seg.capturing else "#6366f1")
        if thr is not None and self.seg.auto:
            x = min(thr / top, 1.0) * 160
            self.meter.coords(self.meter_thr, x, 0, x, 14)
            self.meter.itemconfigure(self.meter_thr, state="normal")
        else:
            self.meter.itemconfigure(self.meter_thr, state="hidden")

    def _prompt_text(self) -> str:
        if self.current_word == NONE:
            return "Keep your mouth closed and still"
        return f"Mouth: {self.current_word}"

    def _push_phone_status(self) -> None:
        mode = self.mode
        if mode == TAB_TRAIN and self.current_word:
            prompt = self._prompt_text()
        elif mode == TAB_USE:
            prompt = "Ready: mouth a phrase"
        else:
            prompt = "Connected. Continue on the PC."
        self.link.set_status(prompt=prompt, capturing=self.seg.capturing)

    # ================================================================================ training

    def _counts(self) -> dict[str, int]:
        c = {w: 0 for w in self.classes}
        for t in self.takes:
            if t.word in c:
                c[t.word] += 1
        return c

    def _refresh_words(self) -> None:
        counts = self._counts()
        target = self.settings["takes_per_word"]
        outputs = self.settings["outputs"]
        self.word_list.delete(0, "end")
        for i, w in enumerate(self.classes):
            s = self.session[w]
            mark = "✓" if s >= target else " "
            out = f"  → {outputs[w]}" if outputs.get(w) else ""
            self.word_list.insert("end", f" {mark}  {display(w)}{out}   ({s}/{target} now, {counts[w]} total)")
            if w == self.current_word:
                self.word_list.selection_clear(0, "end")
                self.word_list.selection_set(i)
                self.word_list.see(i)
        self.prompt.configure(text=self._prompt_text() if self.current_word else "Add a phrase to start")
        done = sum(min(self.session[w], target) for w in self.classes)
        total = target * len(self.classes)
        self.session_bar["value"] = done / total if total else 0
        if done >= total:
            self.session_label.configure(text="Session done! Take the AirPod out and back in, then "
                                              "Start next session. More sessions help most.")
        else:
            self.session_label.configure(text=f"This session: {done} of {total} takes")

    def _pick_next_word(self) -> None:
        classes = self.classes
        if not classes:
            self.current_word = None
            return
        fewest = min(self.session[w] for w in classes)
        options = [w for w in classes if self.session[w] == fewest]
        if len(options) > 1 and self._last_prompted in options:
            options.remove(self._last_prompted)
        self.current_word = random.choice(options)

    def _next_session(self) -> None:
        self.session = Counter()
        self._pick_next_word()
        self._refresh_words()
        self._flash("New session. Re-seat the AirPod, keep your head still, and go.", GREEN)

    def _on_word_click(self, _event) -> None:
        sel = self.word_list.curselection()
        if sel:
            self.current_word = self.classes[sel[0]]
            self.prompt.configure(text=self._prompt_text())
            self._push_phone_status()

    def _add_word(self) -> None:
        w = self.new_word.get().strip()
        if not w or w in self.settings["words"] or w == NONE:
            return
        self.settings["words"].append(w)
        out = self.new_output.get().strip()
        if out:
            self.settings["outputs"][w] = out
        self.new_word.delete(0, "end")
        self.new_output.delete(0, "end")
        self.current_word = w
        self._save_settings()
        self._takes_changed()

    def _remove_word(self) -> None:
        sel = self.word_list.curselection()
        if not sel:
            return
        w = self.classes[sel[0]]
        if w == NONE:
            messagebox.showinfo("SilentPods", "(mouth closed) is always needed: it teaches SilentPods what "
                                              "saying nothing looks like.")
            return
        n = self._counts()[w]
        if n and not messagebox.askyesno("Remove phrase", f"Remove '{w}' and its {n} takes?"):
            return
        self.settings["words"].remove(w)
        self.settings["outputs"].pop(w, None)
        self.takes = [t for t in self.takes if t.word != w]
        self.current_word = None
        self._pick_next_word()
        self._save_settings()
        self._takes_changed()

    def _edit_list(self) -> None:
        """Edit every phrase at once: one per line, 'phrase => what it types' for a different output."""
        win = tk.Toplevel(self.root)
        win.title("Edit phrases")
        win.geometry("520x560")
        win.transient(self.root)
        ttk.Label(win, padding=(10, 8), wraplength=490, justify="left", text=(
            "One phrase per line. To type something else, write:  phrase => text\n"
            "Keys: {enter} {tab} {backspace} {space}.  Example:  new line => {enter}\n"
            "(mouth closed) is always included.")).pack(anchor="w")
        box = tk.Text(win, font=("Segoe UI", 11), wrap="none", undo=True)
        box.pack(fill="both", expand=True, padx=10)
        outs = self.settings["outputs"]
        box.insert("end", "\n".join(f"{w} => {outs[w]}" if outs.get(w) else w for w in self.settings["words"]))
        row = ttk.Frame(win, padding=10)
        row.pack(fill="x")

        def save() -> None:
            words: list[str] = []
            outputs: dict[str, str] = {}
            for line in box.get("1.0", "end").splitlines():
                phrase, _, out = line.partition("=>")
                phrase = " ".join(phrase.split())
                if not phrase or phrase == NONE or phrase == NONE_NAME or phrase in words:
                    continue
                words.append(phrase)
                if out.strip():
                    outputs[phrase] = out.strip()
            removed = [w for w in self.settings["words"] if w not in words]
            lost = sum(1 for t in self.takes if t.word in removed)
            if lost and not messagebox.askyesno(
                    "Edit phrases", f"{len(removed)} phrase(s) removed. Delete their {lost} takes?", parent=win):
                return
            self.settings["words"] = words
            self.settings["outputs"] = outputs
            self.takes = [t for t in self.takes if t.word not in removed]
            if self.current_word not in self.classes:
                self.current_word = None
                self._pick_next_word()
            self._save_settings()
            self._takes_changed()
            win.destroy()

        ttk.Button(row, text="Save", command=save).pack(side="right")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right", padx=6)
        box.focus_set()

    def _undo_take(self) -> None:
        if not self.takes:
            return
        t = self.takes.pop()
        if self.session[t.word] > 0:
            self.session[t.word] -= 1
        self.current_word = t.word
        self._takes_changed()
        self._flash(f"Removed the last take of '{display(t.word)}'.", GREY)

    def _delete_all(self) -> None:
        if not self.takes:
            return
        if not messagebox.askyesno("Delete all takes",
                                   f"Delete all {len(self.takes)} takes and start training from scratch?\n"
                                   "This can't be undone."):
            return
        self.takes = []
        self.session = Counter()
        self._pick_next_word()
        self._takes_changed()
        self._set_eval_text("Record a few takes of every phrase and the score appears here.")

    def _flash(self, text: str, color: str) -> None:
        self.train_feedback.configure(text=text, foreground=color)
        if self.mode == TAB_USE:
            self.use_hint.configure(text=text)

    def _set_eval_text(self, text: str) -> None:
        self.eval_text.configure(state="normal")
        self.eval_text.delete("1.0", "end")
        self.eval_text.insert("end", text)
        self.eval_text.configure(state="disabled")

    def _run_selftest(self) -> None:
        """Leave-one-out score in the background; reruns once more if takes changed meanwhile."""
        if self._selftest_running:
            self._selftest_dirty = True
            return
        takes = self._usable_takes()
        counts = Counter(t.word for t in takes)
        if len(counts) < 2 or min(counts.values()) < 2:
            return
        self._selftest_running = True
        self._selftest_dirty = False

        def work() -> None:
            try:
                result = self._selftest.run(takes)
            except Exception as e:  # noqa: BLE001
                result = e
            self.root.after(0, self._selftest_done, result)

        threading.Thread(target=work, daemon=True).start()

    def _selftest_done(self, result) -> None:
        self._selftest_running = False
        if isinstance(result, Exception):
            self._set_eval_text(f"Self-test failed: {result}")
        elif result is not None:
            text = result.report().replace(f"'{NONE}'", NONE_NAME).replace(f"  {NONE}:", f"  {NONE_NAME}:")
            missing = [display(w) for w in self.classes if self._counts()[w] < 2]
            if missing:
                text = "Not trained yet: " + ", ".join(missing) + "\n\n" + text
            self._set_eval_text(text)
        if self._selftest_dirty:
            self._run_selftest()

    # ================================================================================== using

    def _apply_trigger(self) -> None:
        trig = self.trigger_var.get()
        use = self.mode == TAB_USE
        self.seg.auto = use and trig == "auto"
        self.hold.key_name = self.hotkey_var.get()
        self.hold.enabled = use and trig == "hotkey"
        self._save_settings()

    def _on_threshold(self) -> None:
        self.thr_label.configure(text=f"{self.thr_var.get():.0%}")
        self._save_settings()

    def _calibrate(self) -> None:
        if not self.link.streaming:
            messagebox.showinfo("Calibrate", "Connect the iPhone and AirPods first.")
            return
        self.seg.calibrate()

    def _clear_transcript(self) -> None:
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.configure(state="disabled")

    def _prepare_model(self) -> None:
        """Build the model in the background so the first phrase isn't slow."""
        def work() -> None:
            try:
                self._get_model()
            except ValueError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _get_model(self) -> Model:
        with self._model_lock:
            if self.model is None:
                self.model = Model(self._usable_takes())
            return self.model

    def _on_segment(self, samples) -> None:
        mode = self.mode
        if mode == TAB_TRAIN and self.current_word:
            word = self.current_word
            self.takes.append(Take(word, samples, self.link.loc))
            self.session[word] += 1
            self._last_prompted = word
            self._pick_next_word()
            self._takes_changed()
            self._flash(f"Saved: {display(word)} (take {self._counts()[word]})", GREEN)
            self._push_phone_status()
        elif mode == TAB_USE:
            self._recognise(samples)

    def _recognise(self, samples) -> None:
        try:
            model = self._get_model()
        except ValueError as e:
            self.use_hint.configure(text=str(e))
            return
        p = model.predict(samples, self.link.loc, threshold=float(self.thr_var.get()))
        self.transcript.configure(state="normal")
        if p.word == NONE:
            self.transcript.insert("end", "(nothing) ", "unsure")
            self.link.set_status(last="(nothing)", lastOk=False)
        elif p.accepted:
            self.transcript.insert("end", p.word)
            self.transcript.insert("end", f" {p.confidence:.0%}  ", "conf")
            self.link.set_status(last=p.word, lastOk=True)
            if self.type_var.get():
                out = self.settings["outputs"].get(p.word) or p.word
                keyboard_io.type_text(out if "{" in out else out + " ")
        else:
            self.transcript.insert("end", f"(not sure: {p.word}? {p.confidence:.0%}) ", "unsure")
            self.link.set_status(last=f"{p.word}?", lastOk=False)
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    # ================================================================================= misc

    def _save_settings(self) -> None:
        if not hasattr(self, "thr_var"):
            return
        self.settings.update(
            type_words=bool(self.type_var.get()),
            trigger=self.trigger_var.get(),
            hotkey=self.hotkey_var.get(),
            threshold=round(float(self.thr_var.get()), 3),
        )
        store.save_settings(self.settings)

    def close(self) -> None:
        self._save_settings()
        self.hold.stop()
        self.link.close()
        self.root.destroy()


def main() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    root = tk.Tk()
    try:
        link = PhoneLink()
    except OSError:
        root.withdraw()
        messagebox.showerror("SilentPods", "SilentPods is already running (port 47800 is in use).")
        return
    App(root, link)
    root.mainloop()
