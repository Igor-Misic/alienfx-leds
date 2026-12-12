"""Keyboard spectrum analyzer (often called an equalizer): the spectrum of
the microphone, or of what the laptop plays, as bars: low notes on the left,
high notes on the right, drawn through live mode (alienfix spectrum).

Runs in the user's session (the service has no audio access): parec reads
the sound, numpy splits it into bands, LiveFrame lights them.
"""

import itertools
import subprocess

import numpy as np

RATE, HOP, WINDOW = 16000, 512, 2048  # ~31 frames/s
LOW_HZ, HIGH_HZ = 60, 8000  # left and right edge of the keyboard
# Like a spectrum analyzer: bar height in dB (as loudness is heard), all bands
# against one reference, the loudest band lately (an automatic gain).
RANGE_DB = 30.0  # from a full bar down to dark: ~5 dB per key row
REF_FALL = 3.0  # dB/s: the reference follows the music down slowly
REF_MIN = -50.0  # dBFS: quieter sound is not boosted past this (room noise stays dark)
SMOOTH = 0.4  # share of each new frame in a band's level: evens out flicker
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
    """Energy per band in dBFS (a full-scale sine: about 0), bands log-spaced
    from LOW_HZ to HIGH_HZ. Summed, not averaged: wider treble bands collect
    more, so music looks about flat across the keyboard."""
    window = np.hanning(len(samples))
    spec = np.abs(np.fft.rfft(samples * window)) ** 2 / (window.sum() / 2) ** 2
    freqs = np.fft.rfftfreq(len(samples), 1 / RATE)
    edges = np.geomspace(LOW_HZ, HIGH_HZ, n + 1)
    out = []
    for lo, hi in itertools.pairwise(edges):
        sel = spec[(freqs >= lo) & (freqs < hi)]
        out.append(10 * np.log10((sel.sum() if sel.size else spec[np.searchsorted(freqs, lo)]) + 1e-12))
    return np.array(out)


class Bars:
    """Bar heights 0..1 per band: RANGE_DB below the reference is dark, the
    reference is full. A band with little in it stays dark next to a loud one."""

    def __init__(self, n):
        self.n, self.db, self.ref, self.bars = n, None, REF_MIN, np.zeros(n)
        self.level = np.zeros(n)  # this frame's heights, before the slow fall

    def __call__(self, samples, dt):
        now = band_db(samples, self.n)
        self.db = now if self.db is None else self.db + SMOOTH * (now - self.db)
        self.ref = max(float(self.db.max()), self.ref - REF_FALL * dt, REF_MIN)
        level = np.clip((self.db - self.ref + RANGE_DB) / RANGE_DB, 0, 1)
        self.level = level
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


def run(call, layout, source=None, n=20, draw=None):
    """Until Ctrl+C. call: the CLI's D-Bus call(method, sig, *args).
    source: a PulseAudio/PipeWire source name, "speakers" for what the
    laptop plays (the default output's monitor), None for the microphone.
    draw: callable(samples, dt) -> LiveFrame entries; default: the bars."""
    if source == "speakers":
        source = subprocess.check_output(["pactl", "get-default-sink"], text=True).strip() + ".monitor"
    bands = key_bands(layout["keys"], layout["chassis"]["width"], n)
    cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=30"]
    mic = subprocess.Popen([*cmd, *(["--device", source] if source else [])], stdout=subprocess.PIPE)
    bars, buf = Bars(n), np.zeros(WINDOW)
    draw = draw or (lambda samples, dt: frame(bands, bars(samples, dt)))
    call("BeginLive")
    try:
        while len(raw := mic.stdout.read(HOP * 2)) == HOP * 2:
            buf = np.concatenate((buf[HOP:], np.frombuffer(raw, "<i2") / 32768.0))
            call("LiveFrame", "(a(yyyy))", draw(buf, HOP / RATE))
    except KeyboardInterrupt:
        pass
    finally:
        mic.kill()
        call("EndLive")
