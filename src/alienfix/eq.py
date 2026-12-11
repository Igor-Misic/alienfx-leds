"""Keyboard equalizer: the spectrum of the microphone, or of what the laptop
plays, as bars: low notes on the left, high notes on the right, drawn through
live mode (alienfix eq).

Runs in the user's session (the service has no audio access): parec reads
the sound, numpy splits it into bands, LiveFrame lights them.
"""

import itertools
import subprocess

import numpy as np

RATE, HOP, WINDOW = 16000, 512, 2048  # ~31 frames/s
LOW_HZ, HIGH_HZ = 60, 8000  # left and right edge of the keyboard
PEAK_FALL, FLOOR_RISE = 4.0, 2.0  # dB/s: each band follows its own loudness
MIN_SPAN = 20.0  # dB from a band's floor to a full bar
SMOOTH = 0.4  # share of each new frame in a band's level: evens out noise flicker
NOISE_GATE = 6.0  # dB above a band's noise floor before its bar moves
SILENCE_DBFS = -75.0  # quieter than this overall: nothing to show
FALL = 2.5  # bar heights per second: bars drop slowly, rise at once
GREEN, YELLOW, RED, BLACK = (0, 255, 0), (255, 200, 0), (255, 0, 0), (0, 0, 0)


def key_bands(keys, width, n):
    """{id: (band, height)}: band from the key's column, height 0 (bottom row) .. 1 (top row)."""
    vs = [k["v"] for k in keys.values()]
    top, bottom = min(vs), max(vs)
    return {
        int(i): (min(n - 1, int(k["u"] / width * n)), (bottom - k["v"]) / max(bottom - top, 1e-9))
        for i, k in keys.items()
    }


def band_db(samples, n):
    """Power per band in dB, bands log-spaced from LOW_HZ to HIGH_HZ."""
    spec = np.abs(np.fft.rfft(samples * np.hanning(len(samples)))) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1 / RATE)
    edges = np.geomspace(LOW_HZ, HIGH_HZ, n + 1)
    out = []
    for lo, hi in itertools.pairwise(edges):
        sel = spec[(freqs >= lo) & (freqs < hi)]
        out.append(10 * np.log10((sel.mean() if sel.size else spec[np.searchsorted(freqs, lo)]) + 1e-12))
    return np.array(out)


class Bars:
    """Bar heights 0..1 per band. Each band scales to its own recent range,
    so quiet treble moves as much as loud bass. Noise filter: levels are
    smoothed, and a bar only moves NOISE_GATE dB above its band's noise floor
    (the floor follows steady sound such as a fan within seconds)."""

    def __init__(self, n):
        self.n, self.db, self.peak, self.floor, self.bars = n, None, None, None, np.zeros(n)

    def __call__(self, samples, dt):
        now = band_db(samples, self.n)
        if self.db is None:
            self.db, self.floor, self.peak = now, now.copy(), now + MIN_SPAN
        db = self.db = self.db + SMOOTH * (now - self.db)
        self.peak = np.maximum(db, self.peak - PEAK_FALL * dt)
        self.floor = np.minimum(db, self.floor + FLOOR_RISE * dt)
        top = np.maximum(self.peak - self.floor - NOISE_GATE, MIN_SPAN)
        level = np.clip((db - self.floor - NOISE_GATE) / top, 0, 1)
        if 10 * np.log10(np.mean(samples**2) + 1e-12) < SILENCE_DBFS:
            level[:] = 0
        self.bars = np.maximum(level, self.bars - FALL * dt)
        return self.bars


def _mix(c1, c2, k):
    return tuple(round(a + (b - a) * k) for a, b in zip(c1, c2, strict=True))


def color(height):
    """Classic meter: green at the bottom, yellow, red at the top."""
    return _mix(GREEN, YELLOW, height / 0.6) if height < 0.6 else _mix(YELLOW, RED, (height - 0.6) / 0.4)


def frame(bands, bars):
    """[(id, r, g, b)]: a key is lit when its bar reaches it."""
    return [(i, *(color(h) if bars[b] > 0.05 and h <= bars[b] else BLACK)) for i, (b, h) in bands.items()]


def run(call, layout, source=None, n=20):
    """Until Ctrl+C. call: the CLI's D-Bus call(method, sig, *args).
    source: a PulseAudio/PipeWire source name, "speakers" for what the
    laptop plays (the default output's monitor), None for the microphone."""
    if source == "speakers":
        source = subprocess.check_output(["pactl", "get-default-sink"], text=True).strip() + ".monitor"
    bands = key_bands(layout["keys"], layout["chassis"]["width"], n)
    cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=30"]
    mic = subprocess.Popen([*cmd, *(["--device", source] if source else [])], stdout=subprocess.PIPE)
    bars, buf = Bars(n), np.zeros(WINDOW)
    call("BeginLive")
    try:
        while len(raw := mic.stdout.read(HOP * 2)) == HOP * 2:
            buf = np.concatenate((buf[HOP:], np.frombuffer(raw, "<i2") / 32768.0))
            call("LiveFrame", "(a(yyyy))", frame(bands, bars(buf, HOP / RATE)))
    except KeyboardInterrupt:
        pass
    finally:
        mic.kill()
        call("EndLive")
