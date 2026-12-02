"""Small-vocabulary silent-speech recognizer for AirPods motion.

Same approach as joeblau/subvox (MIT): every training take is a template, a new take is matched
to its nearest template with dynamic time warping (DTW), and a leave-one-out + shuffled-label
test tells you whether the motion really tells your words apart. Pure Python, no dependencies.
"""

from __future__ import annotations

import math
import random
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable


# ---------------------------------------------------------------------------------------------
# Samples


@dataclass(slots=True)
class Sample:
    """One CMDeviceMotion reading: user acceleration (g), rotation rate (rad/s), attitude (rad)."""

    t: float
    ax: float
    ay: float
    az: float
    rx: float
    ry: float
    rz: float
    pitch: float
    roll: float
    yaw: float

    def to_list(self) -> list[float]:
        return [self.t, self.ax, self.ay, self.az, self.rx, self.ry, self.rz, self.pitch, self.roll, self.yaw]

    @classmethod
    def from_list(cls, v: list[float]) -> "Sample":
        return cls(*v[:10])

    @classmethod
    def from_packet(cls, p: dict) -> "Sample":
        acc, rot, att = p["acc"], p["rot"], p["att"]
        return cls(float(p["t"]), float(acc[0]), float(acc[1]), float(acc[2]),
                   float(rot[0]), float(rot[1]), float(rot[2]),
                   float(att[0]), float(att[1]), float(att[2]))


def energy(s: Sample) -> float:
    """How much is moving right now. Acceleration is weighted 5x so it is on the rotation's scale."""
    return math.sqrt(s.rx * s.rx + s.ry * s.ry + s.rz * s.rz) + 5 * math.sqrt(s.ax * s.ax + s.ay * s.ay + s.az * s.az)


# ---------------------------------------------------------------------------------------------
# Features


def trim(samples: list[Sample], padding: int = 2) -> list[Sample]:
    """Cut the quiet lead-in and lead-out so takes line up on the mouthing itself."""
    if len(samples) <= 6:
        return samples
    e = [energy(s) for s in samples]
    ordered = sorted(e)
    floor, peak = ordered[len(ordered) // 5], ordered[-1]
    if not peak > floor * 1.5:
        return samples
    threshold = floor + 0.15 * (peak - floor)
    above = [i for i, v in enumerate(e) if v > threshold]
    if not above:
        return samples
    lo, hi = max(0, above[0] - padding), min(len(samples) - 1, above[-1] + padding)
    return samples[lo:hi + 1] if hi - lo + 1 >= 5 else samples


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def frames(samples: list[Sample]) -> list[list[float]]:
    """9 numbers per reading (acceleration, rotation, attitude change), each channel mean-centred."""
    if not samples:
        return []
    o = samples[0]
    out = [[s.ax, s.ay, s.az, s.rx, s.ry, s.rz,
            _wrap(s.pitch - o.pitch), _wrap(s.roll - o.roll), _wrap(s.yaw - o.yaw)] for s in samples]
    for d in range(9):
        mean = sum(f[d] for f in out) / len(out)
        for f in out:
            f[d] -= mean
    return out


def channel_scales(seqs: list[list[list[float]]]) -> list[float]:
    """Standard deviation of each channel over all takes, so no channel dominates the distance."""
    n = 0
    tot = [0.0] * 9
    sq = [0.0] * 9
    for seq in seqs:
        for f in seq:
            for d in range(9):
                tot[d] += f[d]
                sq[d] += f[d] * f[d]
            n += 1
    if n <= 1:
        return [1.0] * 9
    return [max(math.sqrt(max(sq[d] / n - (tot[d] / n) ** 2, 0.0)), 1e-6) for d in range(9)]


def scaled(seq: list[list[float]], scales: list[float]) -> list[list[float]]:
    return [[x / s for x, s in zip(f, scales)] for f in seq]


def dtw(a: list[list[float]], b: list[list[float]], band_fraction: float = 0.25) -> float:
    """Length-normalised DTW distance with a Sakoe-Chiba band: matches a word mouthed faster or slower."""
    n, m = len(a), len(b)
    if not n or not m:
        return math.inf
    band = max(abs(n - m), int(max(n, m) * band_fraction))
    inf = math.inf
    dist = math.dist
    prev = [inf] * (m + 1)
    prev[0] = 0.0
    for i in range(1, n + 1):
        cur = [inf] * (m + 1)
        ai = a[i - 1]
        left = inf
        for j in range(max(1, i - band), min(m, i + band) + 1):
            p = prev[j - 1]
            if prev[j] < p:
                p = prev[j]
            if left < p:
                p = left
            left = dist(ai, b[j - 1]) + p
            cur[j] = left
        prev = cur
    return prev[m] / (n + m)


# ---------------------------------------------------------------------------------------------
# Templates and classifier


@dataclass
class Take:
    word: str
    samples: list[Sample]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"id": self.id, "word": self.word, "created": self.created,
                "samples": [s.to_list() for s in self.samples]}

    @classmethod
    def from_dict(cls, d: dict) -> "Take":
        return cls(d["word"], [Sample.from_list(v) for v in d["samples"]], d.get("id", uuid.uuid4().hex),
                   d.get("created", 0.0))


@dataclass
class Prediction:
    word: str | None
    distance: float
    confidence: float  # 0..1: how much closer the best word is than the runner-up
    runner_up: str | None
    accepted: bool


class Classifier:
    def __init__(self, takes: list[Take]) -> None:
        if len({t.word for t in takes}) < 2:
            raise ValueError("Train at least two words first.")
        raw = [frames(trim(t.samples)) for t in takes]
        self.scales = channel_scales(raw)
        self.entries = [(t.word, scaled(f, self.scales)) for t, f in zip(takes, raw)]

    def predict(self, samples: list[Sample], min_confidence: float = 0.1,
                max_distance: float = math.inf) -> Prediction:
        query = scaled(frames(trim(samples)), self.scales)
        best: dict[str, float] = {}
        for word, seq in self.entries:
            d = dtw(query, seq)
            if d < best.get(word, math.inf):
                best[word] = d
        ranked = sorted(best.items(), key=lambda kv: kv[1])
        (w1, d1), (w2, d2) = ranked[0], ranked[1]
        conf = max(0.0, 1 - d1 / d2) if d2 > 0 else 0.0
        return Prediction(w1, d1, conf, w2, d1 <= max_distance and conf >= min_confidence)


@dataclass
class Evaluation:
    words: list[str]
    confusion: list[list[int]]  # [actual][predicted]
    accuracy: float
    chance: float
    shuffled_mean: float
    p_value: float
    takes: int

    def report(self) -> str:
        verdict = ("Your mouth movements ARE recognisable (p < 0.05)." if self.p_value < 0.05 else
                   "Not yet better than guessing. Add more takes, mouth more clearly, or pick words that "
                   "look more different.")
        lines = [
            f"Correct on {self.accuracy:.0%} of your {self.takes} takes "
            f"(random guessing: {self.shuffled_mean:.0%}).",
            verdict,
            f"p = {self.p_value:.3f}",
        ]
        mixups = []
        for i, a in enumerate(self.words):
            for j, b in enumerate(self.words):
                if i != j and self.confusion[i][j]:
                    mixups.append((self.confusion[i][j], a, b))
        if mixups:
            mixups.sort(reverse=True)
            lines.append("")
            lines.append("Most mixed up:")
            for c, a, b in mixups[:5]:
                lines.append(f"  '{a}' recognised as '{b}': {c}x")
        lines.append("")
        lines.append("Per word:")
        for i, w in enumerate(self.words):
            total = sum(self.confusion[i])
            lines.append(f"  {w}: {self.confusion[i][i]}/{total} right")
        return "\n".join(lines)


def evaluate(takes: list[Take], permutations: int = 200, seed: int | None = None,
             progress: Callable[[float], None] | None = None) -> Evaluation | None:
    """Leave-one-out accuracy plus a shuffled-label test ("is the signal real?")."""
    counts = Counter(t.word for t in takes)
    words = sorted(counts)
    if len(words) < 2 or any(c < 2 for c in counts.values()):
        return None
    raw = [frames(trim(t.samples)) for t in takes]
    sc = channel_scales(raw)
    seqs = [scaled(f, sc) for f in raw]
    n = len(seqs)
    dist = [[0.0] * n for _ in range(n)]
    pairs = n * (n - 1) // 2
    done = 0
    for i in range(n):
        for j in range(i + 1, n):
            dist[i][j] = dist[j][i] = dtw(seqs[i], seqs[j])
            done += 1
        if progress:
            progress(done / max(pairs, 1))
    index = {w: k for k, w in enumerate(words)}
    truth = [index[t.word] for t in takes]
    k = len(words)

    def loo(labels: list[int]) -> list[int]:
        out = []
        for i in range(n):
            best = [math.inf] * k
            row = dist[i]
            for j in range(n):
                if j != i and row[j] < best[labels[j]]:
                    best[labels[j]] = row[j]
            out.append(min(range(k), key=best.__getitem__))
        return out

    pred = loo(truth)
    confusion = [[0] * k for _ in range(k)]
    for p, a in zip(pred, truth):
        confusion[a][p] += 1
    acc = sum(p == a for p, a in zip(pred, truth)) / n
    rng = random.Random(seed)
    null = []
    for _ in range(permutations):
        sh = truth[:]
        rng.shuffle(sh)
        null.append(sum(p == a for p, a in zip(loo(sh), sh)) / n)
    return Evaluation(words, confusion, acc, max(counts.values()) / n, sum(null) / len(null),
                      (sum(1 for a in null if a >= acc) + 1) / (permutations + 1), n)


# ---------------------------------------------------------------------------------------------
# Segmenter: cuts the stream into one-word takes


class Segmenter:
    """Begin/end while a button is held, or automatic: starts when movement rises well above the
    calibrated stillness level and ends after a short quiet gap."""

    PREROLL = 0.3
    HANGOVER = 0.35
    MAX_AUTO = 3.0
    MAX_HOLD = 6.0
    CALIBRATION = 2.0

    def __init__(self, on_segment: Callable[[list[Sample]], None]) -> None:
        self.on_segment = on_segment
        self.auto = False
        self.trigger_ratio = 3.0
        self.noise_floor: float | None = None
        self.level = 0.0
        self.capturing = False
        self.calibrating = False
        self._manual = False
        self._buf: list[Sample] = []
        self._pre: list[Sample] = []
        self._cal: list[float] = []
        self._cal_end: float | None = None
        self._quiet_since: float | None = None

    @property
    def threshold(self) -> float | None:
        return None if self.noise_floor is None else self.noise_floor * self.trigger_ratio

    def begin(self) -> None:
        if self.capturing:
            return
        self._manual = True
        self.capturing = True
        self._buf = list(self._pre)

    def end(self) -> None:
        if self.capturing and self._manual:
            self._finish()

    def cancel(self) -> None:
        self._buf = []
        self.capturing = False
        self._manual = False

    def calibrate(self) -> None:
        self._cal = []
        self._cal_end = None
        self.calibrating = True

    def feed(self, s: Sample) -> None:
        self.level = self.level * 0.6 + energy(s) * 0.4
        if self.calibrating:
            if self._cal_end is None:
                self._cal_end = s.t + self.CALIBRATION
            self._cal.append(self.level)
            if s.t >= self._cal_end:
                ordered = sorted(self._cal)
                self.noise_floor = max(ordered[len(ordered) // 2], 1e-4)
                self.calibrating = False
        self._pre.append(s)
        while self._pre and self._pre[0].t < s.t - self.PREROLL:
            self._pre.pop(0)

        if self.capturing:
            self._buf.append(s)
            duration = s.t - self._buf[0].t
            if self._manual:
                if duration > self.MAX_HOLD:
                    self._finish()
                return
            thr = self.threshold
            if thr is not None:
                if self.level < thr * 0.7:
                    if self._quiet_since is None:
                        self._quiet_since = s.t
                    if s.t - self._quiet_since > self.HANGOVER:
                        self._finish()
                        return
                else:
                    self._quiet_since = None
            if duration > self.MAX_AUTO:
                self._finish()
        elif self.auto and not self.calibrating:
            thr = self.threshold
            if thr is not None and self.level > thr:
                self._manual = False
                self.capturing = True
                self._quiet_since = None
                self._buf = list(self._pre)

    def _finish(self) -> None:
        seg, self._buf = self._buf, []
        self.capturing = False
        self._manual = False
        self._quiet_since = None
        if len(seg) >= 4 and seg[-1].t - seg[0].t >= 0.15:
            self.on_segment(seg)
