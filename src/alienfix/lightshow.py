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
    "mirror": "Mirror: a meter from the middle out to both sides, wider when louder",
}
BEAT_JUMP = 1.4  # bass this many times its recent average: a beat
BEAT_GAP = 0.18  # s, at most ~5 beats a second
BEAT_FLOOR = 0.15  # bass level under which nothing counts as a beat
BLACK = (0, 0, 0)


def hue(h, k=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, 1.0, max(0.0, min(1.0, k)))
    return (round(r * 255), round(g * 255), round(b * 255))


class Sound:
    """Turns band levels into the few numbers the styles use."""

    def __init__(self, n):
        self.bars, self.n = Bars(n), n
        self.avg, self.since, self.drift = 0.0, 1.0, 0.0

    def __call__(self, samples, dt):
        heights = self.bars(samples, dt)  # 0..1, drop slowly: the visible level
        level = self.bars.level  # 0..1, this frame
        low = max(1, self.n // 5)
        bass = float(level[:low].mean())
        loud = float(heights.mean())
        total = float(level.sum())
        center = float((level * np.arange(self.n)).sum() / total / (self.n - 1)) if total > 1e-6 else 0.0
        self.since += dt
        beat = bass > BEAT_FLOOR and bass > BEAT_JUMP * self.avg + 0.05 and self.since > BEAT_GAP
        if beat:
            self.since = 0.0
        self.avg += (bass - self.avg) * min(1.0, dt / 0.5)  # ~0.5 s memory
        self.drift += dt * (0.02 + 0.1 * loud)  # colors wander faster when it is loud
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

    def __call__(self, s, dt, drift=0.0):
        self.t += dt
        return [(i, *c) for i, c in getattr(self, "_" + self.style)(s, dt, drift).items()]

    def _pulse(self, s, dt, drift):
        self.pulse = max(s["bass"], self.pulse - 2.5 * dt)  # rise at once, fade fast
        color = hue(0.75 * s["center"] + drift, 0.08 + 0.92 * self.pulse)
        return dict.fromkeys(self.pos, color)

    def _burst(self, s, dt, drift):
        if s["beat"]:
            self.rings.append((self.t, 0.75 * s["center"] + drift))
        speed = 18.0  # key units per second
        reach = math.hypot(self.width / 2, 4.0) + 2
        self.rings = [(b, h) for b, h in self.rings if (self.t - b) * speed < reach][-6:]
        base = 0.06 + 0.2 * s["loud"]
        out = {}
        for i, (u, v) in self.pos.items():
            r = math.hypot(u - self.cu, (v - self.cv) * 1.6)
            best, color = base, hue(drift, base)
            for born, h in self.rings:
                k = 1 - abs(r - (self.t - born) * speed) / 1.5
                if k > best:
                    best, color = k, hue(h, k)
            out[i] = color
        return out

    def _sparkle(self, s, dt, drift):
        heights = s["heights"]
        chance = dt * 40 * s["loud"] ** 1.5  # flashes per key per second: none in silence, more when loud
        for i, (u, _v) in self.pos.items():
            band = min(self.n - 1, int(u / self.width * self.n))
            if self.rng.random() < chance * (0.3 + heights[band]):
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
            self.rings.append((self.t, 0.75 * s["center"] + drift))
        speed = 1.2 * self.width  # crosses in under a second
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
        reach = s["loud"] ** 0.7 * (self.width / 2 + 0.5)
        out = {}
        for i, (u, _v) in self.pos.items():
            d = abs(u - self.cu)
            if d <= reach:
                out[i] = hue(drift + 0.33 * d / (self.width / 2), 1.0 if reach - d > 0.5 else 0.5 + reach - d)
            else:
                out[i] = BLACK
        return out


def drawer(style, layout, n=20, seed=None):
    """Callable(samples, dt) -> LiveFrame entries, for spectrum.run."""
    sound = Sound(n)
    show = Show(style, layout["keys"], layout["chassis"]["width"], n, seed)
    return lambda samples, dt: show(sound(samples, dt), dt, sound.drift)
