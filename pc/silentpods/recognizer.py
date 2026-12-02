"""Silent-speech recognizer for AirPods motion: a port of Spiro-12/silent-speech's DTW + kNN model (MIT).

Pipeline (their preprocessing spec v1, web/src/ml/preprocess.ts and knn.ts):
  0. Mirror a right-AirPod take into the left AirPod's frame: rotation (x, -y, -z), acceleration (-x, y, z).
  1. Put the readings on an exact 50 Hz grid (linear interpolation).
  2. Use 6 channels: rotation rate x/y/z and user acceleration x/y/z.
  3. High-pass at 1 Hz (2nd-order Butterworth, forward and backward) to drop slow head drift.
  4. Stretch every take to 96 points.
  5. Normalise each take on its own (mean 0, spread 1), spread floored at half the typical spread.
Matching: dependent DTW (squared distance, Sakoe-Chiba band of 5 points), then the 3 closest takes vote
(weight 1/distance). Confidence = vote share x separation, where separation is a softmax over each word's
closest distance plus two pretend competitors: "unknown" at 1.7 x the typical same-word distance and
"stillness" at 1.25 x the take's energy. A "none" word (mouth closed and still) is learned like any other.
"""

from __future__ import annotations

import math
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

NONE = "none"  # the "mouth closed, say nothing" class
GRID_HZ = 50.0
L = 96
HP_HZ = 1.0
BAND = 0.05
K = 3
SEPARATION_TAU = 0.1
UNKNOWN_AT = 1.7
SILENCE_AT = 1.25
MIRROR = np.array([1.0, -1.0, -1.0, -1.0, 1.0, 1.0])  # rr.x rr.y rr.z ua.x ua.y ua.z for a right-bud take
RADIUS = max(1, int(math.floor(BAND * L + 0.5)))


# ---------------------------------------------------------------------------------------------
# Samples and takes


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
    """How much is moving right now (for the movement meter and automatic mode)."""
    return math.sqrt(s.rx * s.rx + s.ry * s.ry + s.rz * s.rz) + 5 * math.sqrt(s.ax * s.ax + s.ay * s.ay + s.az * s.az)


@dataclass
class Take:
    word: str
    samples: list[Sample]
    loc: str = ""  # "left" / "right" AirPod that sent the motion ("" = unknown)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"id": self.id, "word": self.word, "loc": self.loc, "created": self.created,
                "samples": [s.to_list() for s in self.samples]}

    @classmethod
    def from_dict(cls, d: dict) -> "Take":
        return cls(d["word"], [Sample.from_list(v) for v in d["samples"]], d.get("loc", ""),
                   d.get("id", uuid.uuid4().hex), d.get("created", 0.0))


# ---------------------------------------------------------------------------------------------
# Preprocessing (steps 0-4)


def _butter_highpass2(fc: float, fs: float = GRID_HZ) -> tuple[np.ndarray, np.ndarray]:
    k = math.tan(math.pi * fc / fs)
    k2 = k * k
    norm = 1 / (1 + math.sqrt(2) * k + k2)
    b = np.array([norm, -2 * norm, norm])
    a = np.array([1.0, 2 * (k2 - 1) * norm, (1 - math.sqrt(2) * k + k2) * norm])
    return b, a


_B, _A = _butter_highpass2(HP_HZ)
# scipy.signal.lfilter_zi for a 2nd-order filter: (I - companion(a).T) zi = b[1:] - a[1:] * b[0]
_ZI = np.linalg.solve(np.array([[1 + _A[1], -1.0], [_A[2], 1.0]]),
                      np.array([_B[1] - _A[1] * _B[0], _B[2] - _A[2] * _B[0]]))


def _lfilter(x: np.ndarray, z0: np.ndarray) -> np.ndarray:
    """Transposed direct form II along axis 0 for every column at once (x: n x C, z0: 2 x C)."""
    b0, b1, b2 = _B
    a1, a2 = _A[1], _A[2]
    z1, z2 = z0[0].copy(), z0[1].copy()
    y = np.empty_like(x)
    for i in range(x.shape[0]):
        xi = x[i]
        yi = b0 * xi + z1
        z1 = b1 * xi + z2 - a1 * yi
        z2 = b2 * xi - a2 * yi
        y[i] = yi
    return y


def _filtfilt(x: np.ndarray) -> np.ndarray:
    """scipy.signal.filtfilt(b, a, x, axis=0, padtype='odd', padlen=min(9, n-1))."""
    n = x.shape[0]
    e = min(9, n - 1)
    if e > 0:
        ext = np.concatenate([2 * x[0] - x[e:0:-1], x, 2 * x[-1] - x[-2:-e - 2:-1]])
    else:
        ext = x.copy()
    fwd = _lfilter(ext, np.outer(_ZI, ext[0]))[::-1]
    bwd = _lfilter(fwd, np.outer(_ZI, fwd[0]))[::-1]
    return bwd[e:e + n]


def preprocess_raw(samples: list[Sample], loc: str = "") -> np.ndarray:
    """Steps 0-4. Returns an L x 6 array."""
    t = np.array([s.t for s in samples], dtype=float)
    v = np.array([[s.rx, s.ry, s.rz, s.ax, s.ay, s.az] for s in samples], dtype=float)
    order = np.argsort(t, kind="stable")
    t, v = t[order], v[order]
    keep = np.concatenate([[True], np.diff(t) > 0])
    t, v = t[keep], v[keep]
    if loc == "right":
        v = v * MIRROR
    n = int(math.floor((t[-1] - t[0]) * GRID_HZ + 1e-6)) + 1
    grid = t[0] + np.arange(n) / GRID_HZ
    g = np.stack([np.interp(grid, t, v[:, c]) for c in range(6)], axis=1)
    if n > 1:
        g = _filtfilt(g)
    pos = np.arange(L) * (n - 1) / (L - 1)
    return np.stack([np.interp(pos, np.arange(n), g[:, c]) for c in range(6)], axis=1)


def std_floor(raws: list[np.ndarray]) -> np.ndarray:
    """Per-channel spread floor: 0.5 x the median of every training take's own spread."""
    if not raws:
        return np.full(6, 1e-8)
    return np.maximum(0.5 * np.median(np.stack([r.std(axis=0) for r in raws]), axis=0), 1e-8)


def normalise(raw: np.ndarray, floor: np.ndarray) -> np.ndarray:
    return (raw - raw.mean(axis=0)) / np.maximum(raw.std(axis=0), floor)


# ---------------------------------------------------------------------------------------------
# DTW, vectorised over many templates


def dtw_many(q: np.ndarray, T: np.ndarray, radius: int = RADIUS) -> np.ndarray:
    """DTW distance from q (L x C) to every template in T (N x L x C). Squared local cost, no normalisation."""
    N = T.shape[0]
    if N == 0:
        return np.zeros(0)
    Tt = np.ascontiguousarray(T.transpose(1, 2, 0))  # L x C x N
    cost = np.zeros((L, L, N))  # cost[i, j] = squared distance between q[i] and every template's j-th point
    for c in range(q.shape[1]):
        cost += (q[:, None, c, None] - Tt[None, :, c, :]) ** 2
    inf = np.full(N, np.inf)
    prev = np.full((L + 1, N), np.inf)
    prev[0] = 0.0
    minimum = np.minimum
    for i in range(L):
        cur = np.full((L + 1, N), np.inf)
        lo, hi = max(0, i - radius), min(L - 1, i + radius)
        left = inf
        ci = cost[i]
        for j in range(lo, hi + 1):
            left = ci[j] + minimum(minimum(prev[j], prev[j + 1]), left)
            cur[j + 1] = left
        prev = cur
    return prev[L]


# ---------------------------------------------------------------------------------------------
# Decision


@dataclass
class Prediction:
    word: str
    confidence: float
    runner_up: str | None
    accepted: bool


def decide(dist: np.ndarray, labels: list[str], d_ref: float | None, q_energy: float,
           threshold: float) -> Prediction:
    """kNN vote + confidence from the distances to every template (labels[i] belongs to dist[i])."""
    classes = sorted(set(labels))
    idx = {c: i for i, c in enumerate(classes)}
    y = np.array([idx[w] for w in labels])
    nearest = np.full(len(classes), np.inf)
    np.minimum.at(nearest, y, dist)
    k = min(K, len(dist))
    order = np.argsort(dist, kind="stable")[:k]
    w = np.zeros(len(classes))
    for o in order:
        w[y[o]] += 1 / (dist[o] + 1e-9)
    voted = [i for i in range(len(classes)) if w[i] > 0]
    best = sorted(voted, key=lambda i: (-w[i], nearest[i], i))[0]
    d_best = float(nearest.min())
    safe = len(classes) >= 2 and d_ref is not None and d_ref > 0 and math.isfinite(d_ref)
    tau = SEPARATION_TAU * d_ref if safe else SEPARATION_TAU * d_best + 1e-12
    d_unknown = UNKNOWN_AT * d_ref if safe else math.inf
    d_still = SILENCE_AT * q_energy if safe else math.inf
    m = -min(d_best, d_unknown, d_still) / tau

    def share(d: float) -> float:
        return math.exp(-d / tau - m) if math.isfinite(d) else 0.0

    z = share(d_unknown) + share(d_still) + sum(share(d) for d in nearest)
    label = classes[best]
    conf = (w[best] / w.sum()) * (share(nearest[best]) / z + (share(d_still) / z if label == NONE else 0.0))
    if not safe:
        conf = min(conf, threshold / 2)
    rest = sorted((i for i in range(len(classes)) if i != best), key=lambda i: nearest[i])
    return Prediction(label, float(conf), classes[rest[0]] if rest else None,
                      label != NONE and conf >= threshold)


def _median_finite(v: np.ndarray) -> float | None:
    v = v[np.isfinite(v)]
    return float(np.median(v)) if len(v) else None


class Model:
    """Every take is a template. Training is just preprocessing them, so it takes a moment."""

    def __init__(self, takes: list[Take]) -> None:
        if len({t.word for t in takes}) < 2:
            raise ValueError("Train at least two words first.")
        raws = [preprocess_raw(t.samples, t.loc) for t in takes]
        self.floor = std_floor(raws)
        self.X = np.stack([normalise(r, self.floor) for r in raws])
        self.labels = [t.word for t in takes]
        self.d_ref = self._reference_distance()

    def _reference_distance(self) -> float | None:
        """Median over templates of the distance to the nearest other take of the same word."""
        nn = np.full(len(self.labels), np.inf)
        by_word: dict[str, list[int]] = {}
        for i, w in enumerate(self.labels):
            by_word.setdefault(w, []).append(i)
        for ids in by_word.values():
            for a, i in enumerate(ids):
                others = ids[a + 1:]
                if not others:
                    continue
                d = dtw_many(self.X[i], self.X[others])
                nn[i] = min(nn[i], d.min())
                for o, dv in zip(others, d):
                    nn[o] = min(nn[o], dv)
        return _median_finite(nn)

    def predict(self, samples: list[Sample], loc: str = "", threshold: float = 0.5) -> Prediction:
        q = normalise(preprocess_raw(samples, loc), self.floor)
        return decide(dtw_many(q, self.X), self.labels, self.d_ref, float((q * q).sum()), threshold)


# ---------------------------------------------------------------------------------------------
# Self-test: leave one out


@dataclass
class Evaluation:
    words: list[str]
    confusion: list[list[int]]  # [actual][predicted]
    accuracy: float
    chance: float
    takes: int
    wrong_ids: list[str]  # takes that a model of all the other takes gets wrong

    def report(self) -> str:
        lines = [f"Correct on {self.accuracy:.0%} of your {self.takes} takes (guessing would get {self.chance:.0%})."]
        if self.accuracy >= 0.9:
            lines.append("Great: it knows your words well.")
        elif self.accuracy >= 0.7:
            lines.append("Good. More takes, or another session later, will make it better.")
        else:
            lines.append("Still weak. Mouth bigger and the same way each time, keep your head still, wear one "
                         "AirPod, and use phrases with different numbers of syllables.")
        mixups = sorted(((self.confusion[i][j], a, b) for i, a in enumerate(self.words)
                         for j, b in enumerate(self.words) if i != j and self.confusion[i][j]), reverse=True)
        if mixups:
            lines += ["", "Most mixed up:"] + [f"  '{a}' taken for '{b}': {c}x" for c, a, b in mixups[:5]]
        lines += ["", "Per word:"]
        for i, w in enumerate(self.words):
            lines.append(f"  {w}: {self.confusion[i][i]}/{sum(self.confusion[i])} right")
        return "\n".join(lines)


class SelfTest:
    """Leave-one-out score that only compares new takes with the others, so it stays quick with hundreds of
    takes. Each take is classified by all the other takes (norm floor and d_ref from all takes, like Spiro's LOO).
    The pairwise distances are kept between runs; they are recomputed only if the spread floor moves > 10%."""

    def __init__(self) -> None:
        self._raw: dict[str, np.ndarray] = {}
        self._ids: list[str] = []
        self._X: list[np.ndarray] = []
        self._D = np.zeros((0, 0))
        self._floor: np.ndarray | None = None

    def _sync(self, takes: list[Take], progress: Callable[[float], None] | None) -> None:
        for t in takes:
            if t.id not in self._raw:
                self._raw[t.id] = preprocess_raw(t.samples, t.loc)
        wanted = {t.id for t in takes}
        for gone in [i for i in self._raw if i not in wanted]:
            del self._raw[gone]
        floor = std_floor([self._raw[t.id] for t in takes])
        if self._floor is None or np.any(np.abs(floor - self._floor) > 0.1 * self._floor):
            self._floor, self._ids, self._X, self._D = floor, [], [], np.zeros((0, 0))
        keep = [k for k, i in enumerate(self._ids) if i in wanted]
        if len(keep) != len(self._ids):
            self._ids = [self._ids[k] for k in keep]
            self._X = [self._X[k] for k in keep]
            self._D = self._D[np.ix_(keep, keep)]
        known = set(self._ids)
        new = [t for t in takes if t.id not in known]
        for n, t in enumerate(new):
            x = normalise(self._raw[t.id], self._floor)
            d = dtw_many(x, np.stack(self._X)) if self._X else np.zeros(0)
            m = len(self._ids)
            D = np.zeros((m + 1, m + 1))
            D[:m, :m] = self._D
            D[m, :m] = d
            D[:m, m] = d
            self._D = D
            self._ids.append(t.id)
            self._X.append(x)
            if progress:
                progress((n + 1) / len(new))

    def run(self, takes: list[Take], progress: Callable[[float], None] | None = None) -> Evaluation | None:
        counts = Counter(t.word for t in takes)
        words = sorted(counts)
        if len(words) < 2 or any(c < 2 for c in counts.values()):
            return None
        self._sync(takes, progress)
        pos = {i: k for k, i in enumerate(self._ids)}
        order = [pos[t.id] for t in takes]
        D = self._D[np.ix_(order, order)]
        X = [self._X[k] for k in order]
        n = len(takes)
        labels = [t.word for t in takes]
        lab = np.array(labels, dtype=object)
        same = (lab[:, None] == lab[None, :]) & ~np.eye(n, dtype=bool)
        d_ref = _median_finite(np.where(same, D, np.inf).min(axis=1))
        idx = {w: k for k, w in enumerate(words)}
        confusion = [[0] * len(words) for _ in words]
        wrong = []
        for i in range(n):
            keep = np.arange(n) != i
            p = decide(D[i, keep], [labels[j] for j in range(n) if j != i], d_ref, float((X[i] ** 2).sum()), 0.0)
            confusion[idx[labels[i]]][idx[p.word]] += 1
            if p.word != labels[i]:
                wrong.append(takes[i].id)
        correct = sum(confusion[i][i] for i in range(len(words)))
        return Evaluation(words, confusion, correct / n, max(counts.values()) / n, n, wrong)


def evaluate(takes: list[Take], progress: Callable[[float], None] | None = None) -> Evaluation | None:
    """One-off leave-one-out score (see SelfTest)."""
    return SelfTest().run(takes, progress)


# ---------------------------------------------------------------------------------------------
# Segmenter: cuts the stream into takes


class Segmenter:
    """Push to talk: a take runs from 0.3 s before the press to 0.3 s after the release (like Spiro's
    dashboard). Automatic mode starts when movement rises well above the calibrated stillness level."""

    PAD = 0.3
    HANGOVER = 0.35
    MAX_AUTO = 4.0
    MAX_HOLD = 10.0
    MIN_HOLD = 0.25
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
        self._released_at: float | None = None
        self._pressed_at: float | None = None
        self._buf: list[Sample] = []
        self._pre: list[Sample] = []
        self._cal: list[float] = []
        self._cal_end: float | None = None
        self._quiet_since: float | None = None
        self._last_t: float | None = None

    @property
    def threshold(self) -> float | None:
        return None if self.noise_floor is None else self.noise_floor * self.trigger_ratio

    def begin(self) -> None:
        if self.capturing:
            return
        self._manual = True
        self.capturing = True
        self._released_at = None
        self._pressed_at = self._last_t
        self._buf = list(self._pre)

    def end(self) -> None:
        if self.capturing and self._manual and self._released_at is None:
            self._released_at = self._last_t if self._last_t is not None else 0.0
            if self._pressed_at is not None and self._released_at - self._pressed_at < self.MIN_HOLD:
                self.cancel()  # a tap, not a take

    def cancel(self) -> None:
        self._buf = []
        self.capturing = False
        self._manual = False
        self._released_at = None

    def calibrate(self) -> None:
        self._cal = []
        self._cal_end = None
        self.calibrating = True

    def feed(self, s: Sample) -> None:
        self._last_t = s.t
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
        while self._pre and self._pre[0].t < s.t - self.PAD:
            self._pre.pop(0)

        if self.capturing:
            self._buf.append(s)
            duration = s.t - self._buf[0].t
            if self._manual:
                if self._released_at is not None and s.t >= self._released_at + self.PAD:
                    self._finish()
                elif duration > self.MAX_HOLD:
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
        self._released_at = None
        self._quiet_since = None
        if len(seg) >= 4 and seg[-1].t - seg[0].t >= 0.15:
            self.on_segment(seg)
