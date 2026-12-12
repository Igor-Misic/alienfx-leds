"""Keyboard light show driven by sound (alienfix lightshow): the same audio as
the spectrum analyzer (the microphone, or what the laptop plays), drawn in one
of several styles through live mode. Runs in the user's session, like the
analyzer.

Each frame gets the band levels (0..1, low notes first), the bass, the
loudness, the "brightness" of the sound (where its energy sits, low to high)
and whether a beat just hit (a jump in the bass).
"""

import colorsys
import math
import random

import numpy as np

from .spectrum import Bars

STYLES = {
    "pulse": "Pulse: the whole keyboard throbs with the bass, its color follows the sound",
    "burst": "Burst: every beat sends a ring of color out from the middle",
    "sparkle": "Sparkle: keys flash with the music, more when it is loud, colored by pitch",
    "wave": "Wave: every beat sends a band of color across the keyboard",
    "mirror": "Mirror: a meter from the middle out to both sides, wider with more bass",
}
BEAT_JUMP = 1.6  # bass energy this many times its recent average: a beat
BEAT_GAP = 0.15  # s, at most ~6 beats a second
BEAT_MEMORY = 0.4  # s, the "recent" in recent average
AGC_FALL = 3.0  # dB/s: how fast the automatic range follows the music
AGC_SPAN = 15.0  # dB, the smallest range mapped to 0..1, so noise is not blown up
QUIET_DBFS = -70.0  # bass or overall quieter than this: silence
BLACK = (0, 0, 0)


def hue(h, k=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, 1.0, max(0.0, min(1.0, k)))
    return (round(r * 255), round(g * 255), round(b * 255))


class Range:
    """Automatic range in dB: 0..1 from the quietest to the loudest lately.
    Jumps out at once, creeps back in, so every song uses the whole range."""

    def __init__(self):
        self.lo = self.hi = None

    def __call__(self, db, dt):
        if self.lo is None:
            self.lo, self.hi = db - AGC_SPAN / 2, db + AGC_SPAN / 2
        self.hi = max(db, self.hi - AGC_FALL * dt)
        self.lo = min(db, self.lo + AGC_FALL * dt)
        span = max(self.hi - self.lo, AGC_SPAN)
        return max(0.0, min(1.0, (db - (self.hi - span)) / span))


class Sound:
    """Turns the audio into the few numbers the styles use: band heights (the
    analyzer's, 0..1), bass and loud (0..1, each on its own automatic range),
    where the energy sits (center, 0 low .. 1 high), a beat flag and a color
    drift that steps on every beat."""

    def __init__(self, n):
        self.bars, self.n = Bars(n), n
        self.bass_range, self.loud_range, self.center_range = Range(), Range(), Range()
        self.avg, self.since, self.drift = None, 1.0, 0.0

    def __call__(self, samples, dt):
        heights = self.bars(samples, dt)
        power = 10 ** (self.bars.db / 10)  # linear energy per band, smoothed
        low = max(1, self.n // 5)
        bass_e, total_e = float(power[:low].sum()), float(power.sum())
        bass_db, total_db = 10 * math.log10(bass_e + 1e-12), 10 * math.log10(total_e + 1e-12)
        quiet = total_db < QUIET_DBFS
        bass = 0.0 if quiet or bass_db < QUIET_DBFS else self.bass_range(bass_db, dt)
        loud = 0.0 if quiet else self.loud_range(total_db, dt)
        # where the energy sits, in bands (a log-frequency scale), on its own range
        c = float((power * np.arange(self.n)).sum() / total_e / (self.n - 1)) if total_e > 1e-12 else 0.0
        center = 0.0 if quiet else self.center_range(20 * c, dt)
        self.since += dt
        self.avg = bass_e if self.avg is None else self.avg
        beat = not quiet and bass_e > BEAT_JUMP * self.avg and self.since > BEAT_GAP and bass > 0.3
        if beat:
            self.since = 0.0
            self.drift += 0.09  # a new color on every beat
        self.avg += (bass_e - self.avg) * min(1.0, dt / BEAT_MEMORY)
        self.drift += dt * 0.03 * loud
        return {"heights": heights, "bass": bass, "loud": loud, "center": center, "beat": beat}


class Show:
    """Colors per key for one style. keys: {id: {"u", "v"}} from GetLayout."""

    def __init__(self, style, keys, width, n, seed=None):
        if style not in STYLES:
            raise ValueError(f"style: one of {', '.join(STYLES)}")
        self.style, self.width, self.n = style, width, n
        self.pos = {int(i): (k["u"], k["v"]) for i, k in keys.items()}
        vs = [v for _u, v in self.pos.values()] or [0.0]
        self.cu, self.cv = width / 2, (min(vs) + max(vs)) / 2
        self.rng = random.Random(seed)
        self.t = 0.0
        self.rings = []  # (birth time, hue) for burst and wave
        self.glow = {}  # id -> (strength, hue) for sparkle
        self.pulse = 0.0
        self.last_beat = 0.0

    def __call__(self, s, dt, drift=0.0):
        self.t += dt
        if s["beat"]:
            self.last_beat = self.t
        elif s["loud"] > 0.5 and self.t - self.last_beat > 1.0:  # no beat to follow: keep moving anyway
            s = {**s, "beat": True}
            self.last_beat = self.t
        return [(i, *c) for i, c in getattr(self, "_" + self.style)(s, dt, drift).items()]

    def _pulse(self, s, dt, drift):
        self.pulse = 1.0 if s["beat"] else max(s["bass"] ** 1.5, self.pulse - 3.0 * dt)  # rise at once, fade fast
        color = hue(0.4 * s["center"] + drift, 0.05 + 0.95 * self.pulse)
        return dict.fromkeys(self.pos, color)

    def _burst(self, s, dt, drift):
        if s["beat"]:
            self.rings.append((self.t, 0.4 * s["center"] + drift))
        speed = 16.0  # key units per second
        reach = math.hypot(self.width / 2, 4.0) + 2
        self.rings = [(b, h) for b, h in self.rings if (self.t - b) * speed < reach][-6:]
        base = 0.15 * s["bass"]
        out = {}
        for i, (u, v) in self.pos.items():
            r = math.hypot(u - self.cu, (v - self.cv) * 1.6)
            best, color = base, hue(drift, base)
            for born, h in self.rings:
                k = 1 - abs(r - (self.t - born) * speed) / 2.0
                if k > best:
                    best, color = k, hue(h, k)
            out[i] = color
        return out

    def _sparkle(self, s, dt, drift):
        heights = s["heights"]
        chance = dt * 6 * s["loud"] ** 3  # flashes per key per second: none in silence, more when loud
        if s["beat"]:
            chance = 0.2  # a shower on every beat
        for i, (u, _v) in self.pos.items():
            band = min(self.n - 1, int(u / self.width * self.n))
            if self.rng.random() < chance * (0.4 + heights[band]):
                self.glow[i] = (0.4 + 0.6 * heights[band], band / self.n * 0.8 + drift)
        out = {}
        for i in self.pos:
            k, h = self.glow.get(i, (0.0, 0.0))
            k -= 3.0 * dt
            if k > 0:
                self.glow[i] = (k, h)
                out[i] = hue(h, k)
            else:
                self.glow.pop(i, None)
                out[i] = BLACK
        return out

    def _wave(self, s, dt, drift):
        if s["beat"]:
            self.rings.append((self.t, 0.4 * s["center"] + drift))
        speed = 1.5 * self.width  # crosses in two thirds of a second
        self.rings = [(b, h) for b, h in self.rings if (self.t - b) * speed < self.width + 4][-6:]
        out = {}
        for i, (u, _v) in self.pos.items():
            best, color = 0.0, BLACK
            for born, h in self.rings:
                d = (self.t - born) * speed - u  # how far the band has passed this key
                k = 1 - d / 3 if 0 <= d < 3 else 1 + d / 0.6 if -0.6 < d < 0 else 0.0
                if k > best:
                    best, color = k, hue(h, k)
            out[i] = color
        return out

    def _mirror(self, s, dt, drift):
        self.pulse = 1.0 if s["beat"] else max(0.0, self.pulse - 4.0 * dt)
        reach = s["bass"] ** 1.2 * (self.width / 2 + 0.5)  # the bass moves more than the overall level
        out = {}
        for i, (u, _v) in self.pos.items():
            d = abs(u - self.cu)
            if d <= reach:
                k = 1.0 if reach - d > 0.5 else 0.5 + reach - d
                out[i] = _whiten(hue(drift + 0.33 * d / (self.width / 2), k), 0.5 * self.pulse)  # flash on beats
            else:
                out[i] = BLACK
        return out


def _whiten(c, k):
    return tuple(round(v + (255 - v) * k * (1 if any(c) else 0)) for v in c)


def drawer(style, layout, n=20, seed=None):
    """Callable(samples, dt) -> LiveFrame entries, for spectrum.run."""
    sound = Sound(n)
    show = Show(style, layout["keys"], layout["chassis"]["width"], n, seed)
    return lambda samples, dt: show(sound(samples, dt), dt, sound.drift)
