"""SilentPods for Windows: connect the iPhone, train your words, then mouth them to type."""

from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import keyboard_io, store
from .network import PhoneLink
from .recognizer import Classifier, Segmenter, Take, evaluate

TAB_CONNECT, TAB_TRAIN, TAB_USE = 0, 1, 2
GREEN, ORANGE, GREY = "#1f9d55", "#d97706", "#6b7280"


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
        self.classifier: Classifier | None = None
        self.current_word: str | None = None
        self.evaluating = False
        self._rate_count = 0
        self._rate = 0
        self._rate_t = time.monotonic()
        self._last_status_t = 0.0

        root.title("SilentPods")
        root.geometry("820x620")
        root.minsize(700, 540)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._pick_next_word()
        self._refresh_words()
        self._apply_trigger()
        root.after(20, self._pump)

    # ===================================================================================== UI

    def _build(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Big.TLabel", font=("Segoe UI", 26, "bold"))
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
            "2.  Put your AirPods in (connected to the iPhone) and open the SilentPods app.\n"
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
            f, foreground=GREY, wraplength=740, justify="left",
            text="If Windows asked about the firewall when SilentPods started, click Allow. If the phone still "
                 "can't connect, set this Wi-Fi to a Private network in Windows Settings › Network & internet.",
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
        ttk.Label(left, text="Your words", style="H.TLabel").pack(anchor="w")
        self.word_list = tk.Listbox(left, width=26, height=12, font=("Segoe UI", 11), activestyle="none",
                                    exportselection=False)
        self.word_list.pack(fill="y", expand=True, pady=4)
        self.word_list.bind("<<ListboxSelect>>", self._on_word_click)
        add = ttk.Frame(left)
        add.pack(fill="x")
        self.new_word = ttk.Entry(add)
        self.new_word.pack(side="left", fill="x", expand=True)
        self.new_word.bind("<Return>", lambda e: self._add_word())
        ttk.Button(add, text="Add", command=self._add_word, width=6).pack(side="left", padx=(4, 0))
        ttk.Button(left, text="Remove selected word", command=self._remove_word).pack(fill="x", pady=(6, 0))
        ttk.Button(left, text="Undo last take", command=self._undo_take).pack(fill="x", pady=(4, 0))

        right = ttk.Frame(f, padding=(18, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)
        self.prompt = ttk.Label(right, text="", style="Big.TLabel")
        self.prompt.pack(anchor="w")
        ttk.Label(
            right, wraplength=470, justify="left", font=("Segoe UI", 11),
            text="Hold SPACE (with this window active) or the big button on the iPhone, silently mouth the "
                 "word, then let go. Don't make a sound. Do the same mouth movement each time.",
        ).pack(anchor="w", pady=(6, 4))
        self.train_feedback = ttk.Label(right, text="", font=("Segoe UI", 11, "bold"))
        self.train_feedback.pack(anchor="w", pady=(2, 12))

        ev = ttk.Frame(right)
        ev.pack(fill="x")
        self.eval_btn = ttk.Button(ev, text="Check accuracy", command=self._evaluate)
        self.eval_btn.pack(side="left")
        self.eval_progress = ttk.Progressbar(ev, length=200, maximum=1.0)
        self.eval_progress.pack(side="left", padx=10)
        self.eval_text = tk.Text(right, height=12, wrap="word", font=("Segoe UI", 10), relief="flat",
                                 bg=self.root.cget("bg"))
        self.eval_text.pack(fill="both", expand=True, pady=(8, 0))
        self.eval_text.insert("end", "Train every word about 5 times, then press Check accuracy to see how well "
                                     "SilentPods tells them apart.")
        self.eval_text.configure(state="disabled")
        self._refresh_words()
        return f

    def _build_use(self) -> ttk.Frame:
        f = ttk.Frame(self.tabs, padding=12)
        self.type_var = tk.BooleanVar(value=self.settings["type_words"])
        cb = ttk.Checkbutton(f, text="Type recognised words into the window I'm using", variable=self.type_var,
                             command=self._save_settings)
        cb.pack(anchor="w")
        if not keyboard_io.available:
            cb.state(["disabled"])
            self.type_var.set(False)

        ttk.Label(f, text="How to start a word", style="H.TLabel").pack(anchor="w", pady=(14, 2))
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
        ttk.Radiobutton(r3, text="Automatic: just mouth words (calibrate first, keep still for 2 s)",
                        value="auto", variable=self.trigger_var, command=self._apply_trigger).pack(side="left")
        ttk.Button(r3, text="Calibrate", command=self._calibrate).pack(side="left", padx=6)

        sr = ttk.Frame(f)
        sr.pack(anchor="w", fill="x", pady=(14, 0))
        ttk.Label(sr, text="Strictness:").pack(side="left")
        self.strict_var = tk.DoubleVar(value=self.settings["strictness"])
        ttk.Scale(sr, from_=0.0, to=0.5, variable=self.strict_var, length=220,
                  command=lambda v: self._save_settings()).pack(side="left", padx=6)
        ttk.Label(sr, text="left: types more often, right: skips words it isn't sure about",
                  foreground=GREY).pack(side="left")

        head = ttk.Frame(f)
        head.pack(fill="x", pady=(14, 2))
        ttk.Label(head, text="What it heard", style="H.TLabel").pack(side="left")
        ttk.Button(head, text="Clear", command=self._clear_transcript).pack(side="right")
        self.use_hint = ttk.Label(f, text="", foreground=GREY)
        self.use_hint.pack(anchor="w")
        self.transcript = tk.Text(f, height=10, wrap="word", font=("Segoe UI", 16))
        self.transcript.pack(fill="both", expand=True, pady=(4, 0))
        self.transcript.tag_configure("unsure", foreground="#9ca3af", font=("Segoe UI", 12, "italic"))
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
                self._flash("Add a word first.", ORANGE)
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

    def _update_status(self) -> None:
        link = self.link
        if not link.connected:
            text, color = "Waiting for the iPhone app…", ORANGE
            title = "Waiting for your iPhone"
        elif not link.streaming:
            text, color = f"{link.phone_name} connected · no AirPods motion yet", ORANGE
            title = "iPhone connected: put your AirPods in"
        else:
            text, color = f"{link.phone_name} connected · AirPods {self._rate} readings/s", GREEN
            title = "Connected. Go to 2. Train"
        if self.seg.calibrating:
            text += " · calibrating, keep still…"
        elif self.seg.capturing:
            text += " · listening…"
        self.status.configure(text=text)
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.connect_title.configure(text=title)
        self.discovery_note.configure(text=link.discovery_error or
                                      "Automatic discovery is on (Bonjour).")
        self._push_phone_status()
        if self.mode == TAB_USE:
            self.use_hint.configure(text=self._use_hint())

    def _use_hint(self) -> str:
        if len({t.word for t in self.takes}) < 2:
            return "Train at least two words in tab 2 first."
        trig = self.trigger_var.get()
        if trig == "hotkey":
            return f"Hold {self.hotkey_var.get()} while you mouth a word, in any app."
        if trig == "phone":
            return "Hold the big button on the iPhone while you mouth a word."
        if self.seg.noise_floor is None:
            return "Press Calibrate and keep still for 2 seconds."
        return "Just mouth words. Pause briefly between them."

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

    def _push_phone_status(self) -> None:
        mode = self.mode
        if mode == TAB_TRAIN and self.current_word:
            prompt = f"Mouth: {self.current_word}"
        elif mode == TAB_USE:
            prompt = "Ready: mouth a word"
        else:
            prompt = "Connected. Continue on the PC."
        self.link.set_status(prompt=prompt, capturing=self.seg.capturing)

    # ================================================================================ training

    def _counts(self) -> dict[str, int]:
        c = {w: 0 for w in self.settings["words"]}
        for t in self.takes:
            if t.word in c:
                c[t.word] += 1
        return c

    def _refresh_words(self) -> None:
        counts = self._counts()
        target = self.settings["takes_per_word"]
        self.word_list.delete(0, "end")
        for i, w in enumerate(self.settings["words"]):
            n = counts[w]
            mark = "✓" if n >= target else " "
            self.word_list.insert("end", f" {mark}  {w}    ({n} take{'' if n == 1 else 's'})")
            if w == self.current_word:
                self.word_list.selection_set(i)
                self.word_list.see(i)
        self._update_prompt()

    def _update_prompt(self) -> None:
        if not self.current_word:
            self.prompt.configure(text="Add a word to start")
            return
        n = self._counts().get(self.current_word, 0)
        self.prompt.configure(text=f"Mouth:  {self.current_word}     (take {n + 1})")

    def _pick_next_word(self) -> None:
        words = self.settings["words"]
        if not words:
            self.current_word = None
            return
        counts = self._counts()
        # Round-robin: the word with the fewest takes, in list order after the current one.
        start = (words.index(self.current_word) + 1) if self.current_word in words else 0
        order = words[start:] + words[:start]
        self.current_word = min(order, key=lambda w: counts[w])

    def _on_word_click(self, _event) -> None:
        sel = self.word_list.curselection()
        if sel:
            self.current_word = self.settings["words"][sel[0]]
            self._update_prompt()
            self._push_phone_status()

    def _add_word(self) -> None:
        w = self.new_word.get().strip()
        if not w or w in self.settings["words"]:
            return
        self.settings["words"].append(w)
        self.new_word.delete(0, "end")
        self.current_word = w
        self._save_settings()
        self._refresh_words()

    def _remove_word(self) -> None:
        sel = self.word_list.curselection()
        if not sel:
            return
        w = self.settings["words"][sel[0]]
        n = self._counts()[w]
        if n and not messagebox.askyesno("Remove word", f"Remove '{w}' and its {n} takes?"):
            return
        self.settings["words"].remove(w)
        self.takes = [t for t in self.takes if t.word != w]
        store.save_takes(self.takes)
        self.classifier = None
        self.current_word = None
        self._pick_next_word()
        self._save_settings()
        self._refresh_words()

    def _undo_take(self) -> None:
        if not self.takes:
            return
        t = self.takes.pop()
        store.save_takes(self.takes)
        self.classifier = None
        self.current_word = t.word
        self._refresh_words()
        self._flash(f"Removed the last take of '{t.word}'.", GREY)

    def _flash(self, text: str, color: str) -> None:
        self.train_feedback.configure(text=text, foreground=color)
        if self.mode == TAB_USE:
            self.use_hint.configure(text=text)

    def _evaluate(self) -> None:
        if self.evaluating:
            return
        takes = [t for t in self.takes if t.word in self.settings["words"]]
        self.evaluating = True
        self.eval_btn.state(["disabled"])
        self.eval_progress["value"] = 0

        def work() -> None:
            result = evaluate(takes, progress=lambda p: self.root.after(0, self._eval_progress, p))
            self.root.after(0, self._eval_done, result)

        threading.Thread(target=work, daemon=True).start()

    def _eval_progress(self, p: float) -> None:
        self.eval_progress["value"] = p

    def _eval_done(self, result) -> None:
        self.evaluating = False
        self.eval_btn.state(["!disabled"])
        self.eval_progress["value"] = 1.0
        text = result.report() if result else "Need at least 2 words with at least 2 takes each."
        self.eval_text.configure(state="normal")
        self.eval_text.delete("1.0", "end")
        self.eval_text.insert("end", text)
        self.eval_text.configure(state="disabled")

    # ================================================================================== using

    def _apply_trigger(self) -> None:
        trig = self.trigger_var.get()
        use = self.mode == TAB_USE
        self.seg.auto = use and trig == "auto"
        self.hold.key_name = self.hotkey_var.get()
        self.hold.enabled = use and trig == "hotkey"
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

    def _on_segment(self, samples) -> None:
        mode = self.mode
        if mode == TAB_TRAIN and self.current_word:
            self.takes.append(Take(self.current_word, samples))
            store.save_takes(self.takes)
            self.classifier = None
            word = self.current_word
            n = self._counts()[word]
            self._pick_next_word()
            self._refresh_words()
            self._flash(f"Saved take {n} of '{word}'.", GREEN)
            self._push_phone_status()
        elif mode == TAB_USE:
            self._recognise(samples)

    def _recognise(self, samples) -> None:
        if self.classifier is None:
            takes = [t for t in self.takes if t.word in self.settings["words"]]
            try:
                self.classifier = Classifier(takes)
            except ValueError as e:
                self.use_hint.configure(text=str(e))
                return
        p = self.classifier.predict(samples, min_confidence=float(self.strict_var.get()))
        self.transcript.configure(state="normal")
        if p.accepted:
            self.transcript.insert("end", p.word + " ")
            self.link.set_status(last=p.word, lastOk=True)
            if self.type_var.get():
                keyboard_io.type_text(p.word + " ")
        else:
            self.transcript.insert("end", f"({p.word}?) ", "unsure")
            self.link.set_status(last=f"{p.word}?", lastOk=False)
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    # ================================================================================= misc

    def _save_settings(self) -> None:
        if not hasattr(self, "strict_var"):
            return
        self.settings.update(
            type_words=bool(self.type_var.get()),
            trigger=self.trigger_var.get(),
            hotkey=self.hotkey_var.get(),
            strictness=round(float(self.strict_var.get()), 3),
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
