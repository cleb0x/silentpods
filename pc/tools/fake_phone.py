"""Pretends to be the iPhone app, for testing the PC side without a phone.

    python tools/fake_phone.py            # streams quiet motion + hello packets to 127.0.0.1
    python tools/fake_phone.py --demo     # also 'mouths' words from a small vocabulary on a loop
"""

from __future__ import annotations

import argparse
import json
import math
import random
import socket
import threading
import time

WORDS = {  # word -> (axis frequencies, phase) for a distinctive synthetic motion pattern
    "yes": ((3.0, 0.0, 1.5), 0.0),
    "no": ((0.0, 4.0, 0.0), 0.5),
    "next": ((2.0, 2.0, 0.0), 1.0),
    "back": ((0.0, 1.5, 3.5), 1.5),
    "play": ((5.0, 0.0, 0.0), 2.0),
    "stop": ((1.0, 0.0, 5.0), 2.5),
}


class FakePhone:
    def __init__(self, host: str = "127.0.0.1", port: int = 47800, rate: int = 50, seed: int = 1) -> None:
        self.addr = (host, port)
        self.rate = rate
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.2)
        self.rng = random.Random(seed)
        self.word: str | None = None
        self.word_t0 = 0.0
        self.word_len = 0.6
        self.statuses: list[dict] = []
        self.running = True
        self.t = 1000.0
        threading.Thread(target=self._stream, daemon=True).start()
        threading.Thread(target=self._listen, daemon=True).start()

    def send(self, obj: dict) -> None:
        self.sock.sendto(json.dumps(obj).encode(), self.addr)

    def _stream(self) -> None:
        dt = 1.0 / self.rate
        next_hello = 0.0
        while self.running:
            now = time.monotonic()
            if now >= next_hello:
                self.send({"type": "hello", "device": "Fake iPhone", "airpods": True})
                next_hello = now + 1.0
            self.t += dt
            n = lambda: self.rng.gauss(0, 0.004)  # noqa: E731
            acc, rot = [n(), n(), n()], [n() * 5, n() * 5, n() * 5]
            if self.word in WORDS:
                u = (now - self.word_t0) / self.word_len
                if 0 <= u <= 1:
                    freqs, ph = WORDS[self.word]
                    env = math.sin(math.pi * u)
                    for k, f in enumerate(freqs):
                        if f:
                            acc[k] += 0.05 * env * math.sin(2 * math.pi * f * u + ph)
                            rot[k] += 0.25 * env * math.cos(2 * math.pi * f * u + ph)
            self.send({"type": "m", "t": self.t, "acc": acc, "rot": rot, "att": [0.0, 0.0, 0.0],
                       "q": [0, 0, 0, 1], "loc": "left"})
            time.sleep(dt)

    def _listen(self) -> None:
        while self.running:
            try:
                data, _ = self.sock.recvfrom(4096)
                self.statuses.append(json.loads(data))
            except (socket.timeout, OSError, ValueError):
                continue

    def mouth(self, word: str, hold: bool = True) -> None:
        """Mouth one word (blocking ~1 s). hold=True also presses the phone's big button around it."""
        self.word_len = self.rng.uniform(0.5, 0.75)  # natural speed variation
        if hold:
            self.send({"type": "hold", "down": True})
        time.sleep(0.15)
        self.word, self.word_t0 = word, time.monotonic()
        time.sleep(self.word_len + 0.1)
        self.word = None
        if hold:
            self.send({"type": "hold", "down": False})
        time.sleep(0.35)

    def stop(self) -> None:
        self.running = False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    phone = FakePhone(a.host)
    print("Streaming to", a.host, "- Ctrl+C to stop")
    try:
        while True:
            if a.demo:
                w = random.choice(list(WORDS))
                print("mouthing", w)
                phone.mouth(w)
            else:
                time.sleep(1)
    except KeyboardInterrupt:
        phone.stop()
