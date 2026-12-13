"""alienfix: command line client for alienfixd (system bus, polkit-authorized).

alienfix status | layout | zones
alienfix color '#ff0000'              whole keyboard
alienfix keys Q=#ff0000 L=#00ff00     per key, evdev names (see `alienfix layout`)
alienfix effect wave [--tempo 5] [#c1] [#c2]
alienfix brightness 60
alienfix zone power '#ffffff'         zone ids: see `alienfix zones`
alienfix zone lid pulse [--tempo 6] [#c1] [#c2]   any effect: rainbow, breathing, ...
alienfix models                       the model catalog (* = active)
alienfix model dell-g15-5520 | auto   use that model's lighting map
alienfix on | off
alienfix hotkey                       the Fn + F12 loop, and its current state
alienfix hotkey off on last 'static #800000' 'matrix --tempo 5 #00ff00 #000000' 'lightshow --style mirror'
                                      Fn + F12 steps through these states, one per press
alienfix spectrum [--speakers | --source NAME]   spectrum analyzer ("equalizer"; alias: eq), Ctrl+C stops
alienfix lightshow [--speakers | --source NAME] [--style pulse|burst|sparkle|wave|mirror]   light show to the sound
"""

import functools
import itertools
import json
import os
import shlex
import sys

from gi.repository import Gio, GLib

NAME, PATH, IFACE = "io.github.zeecka.AlienFix", "/io/github/zeecka/AlienFix", "io.github.zeecka.AlienFix1"


def rgb(s):
    s = s.lstrip("#")
    if len(s) != 6:
        raise SystemExit(f"color {s!r}: use #rrggbb")
    return tuple(int(s[i : i + 2], 16) for i in (0, 2, 4))


@functools.cache
def _conn():
    """One connection for the whole run: live mode ends when its caller's connection goes."""
    bus = Gio.BusType.SESSION if os.environ.get("ALIENFIX_BUS") == "session" else Gio.BusType.SYSTEM
    return Gio.bus_get_sync(bus, None)


def call(method, sig=None, *args):  # pylint: disable=keyword-arg-before-vararg
    try:
        r = _conn().call_sync(
            NAME,
            PATH,
            IFACE,
            method,
            GLib.Variant(sig, args) if sig else None,
            None,
            Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
            10000,
            None,
        )
    except GLib.Error as e:
        name = Gio.DBusError.get_remote_error(e) or ""
        Gio.DBusError.strip_remote_error(e)  # strips in place, returns a bool
        raise SystemExit(f"alienfix: {name.rsplit('.', 1)[-1]}: {e.message.split(': ', 1)[-1]}") from None
    return r.unpack() if r else ()


def layout():
    return json.loads(call("GetLayout")[0])


def ids_by_key(lay):
    by = {}
    for kid, k in lay["keys"].items():
        by.setdefault(k["name"], []).append(int(kid))
    return by


def tempo_colors(args, tempo, c1, c2):
    """[--tempo N] [#c1] [#c2] in any order -> (tempo, c1, c2)."""
    cols, i = [], 0
    while i < len(args):
        if args[i] == "--tempo":
            tempo, i = int(args[i + 1]), i + 2
        else:
            cols.append(rgb(args[i]))
            i += 1
    cols += [c1, c2][len(cols) :]
    return tempo, cols[0], cols[1]


def sound_options(rest):
    """(source, style) from spectrum/lightshow words: --speakers, --source NAME, --style NAME."""
    opt = dict(itertools.pairwise([*rest, None]))  # each word -> the word after it
    return ("speakers" if "--speakers" in rest else opt.get("--source")), opt.get("--style")


def hotkey_state(words):
    """One hotkey state: `off`, `on`, `last`, `static #c1`, or
    `EFFECT [--tempo N] [#c1] [#c2] [--speakers|--mic] [--style S]`."""
    words, style = list(words), "pulse"
    source = "mic" if "--mic" in words else "speakers"
    words = [w for w in words if w not in ("--mic", "--speakers")]
    if "--style" in words:
        i = words.index("--style")
        style, words = words[i + 1], words[:i] + words[i + 2 :]
    tempo, c1, c2 = tempo_colors(words[1:], 7, (255, 255, 255), (0, 0, 0))
    return (words[0], tempo, c1, c2, source, style)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "status":
        print(json.dumps(json.loads(call("GetState")[0]), indent=1))
    elif cmd == "layout":
        lay = layout()
        for kid, k in sorted(lay["keys"].items(), key=lambda kv: (kv[1]["row"], kv[1]["u"])):
            print(f"{kid:>4}  {k['name']:<11} {k['legend']}")
    elif cmd == "color":
        call("SetKeyboardColor", "(yyy)", *rgb(rest[0]))
    elif cmd == "keys":
        by = ids_by_key(layout())
        entries = []
        for a in rest:
            name, col = a.split("=")
            if name.upper() not in by:
                raise SystemExit(f"unknown key {name!r} (see `alienfix layout`)")
            entries += [(i, *rgb(col)) for i in by[name.upper()]]
        call("SetKeys", "(a(yyyy))", entries)
    elif cmd == "effect":
        call("SetKeyboardEffect", "(sy(yyy)(yyy))", rest[0], *tempo_colors(rest[1:], 5, (0, 90, 255), (255, 0, 160)))
    elif cmd == "brightness":
        call("SetBrightness", "(y)", int(rest[0]))
    elif cmd == "zones":
        lay = layout()
        print(f"model: {lay['model']['name']} ({lay['model']['support']})")
        for z in lay["zones"]:
            print(
                f"  {z['id']:<8} {z['label']:<40} {'/'.join(z['effects']):<20} "
                f"{'verified' if z['verified'] else 'not verified'}"
            )
    elif cmd == "zone" and len(rest) >= 2 and rest[1].startswith("#"):
        call("SetZoneColor", "(syyy)", rest[0], *rgb(rest[1]))
    elif cmd == "zone":
        call("SetZoneEffect", "(ssy(yyy)(yyy))", rest[0], rest[1], *tempo_colors(rest[2:], 6, (0, 90, 255), (0, 0, 0)))
    elif cmd == "models":
        info = json.loads(call("ListChassis")[0])
        print(
            f"product name: {info['dmi_product'] or '?'}   controllers: "
            f"{', '.join(k for k, v in info['devices'].items() if v is True) or 'none'}"
        )
        for m in sorted(info["models"], key=lambda m: m["name"].lower()):
            mark = "*" if m["id"] == info["model"] else " "
            print(f" {mark} {m['id']:<34} {m['name']:<36} {m['support']}")
        if info["model"] == "generic":
            print(" * generic (nothing matched this machine)")
    elif cmd == "model":
        call("SelectModel", "(s)", "" if rest[0] == "auto" else rest[0])
    elif cmd in ("spectrum", "eq", "lightshow"):
        from . import spectrum  # needs numpy and parec; only these commands do

        source, style = sound_options(rest)
        draw = None
        if cmd == "lightshow":
            from . import lightshow

            draw = lightshow.drawer(style or "pulse", layout())
        spectrum.run(call, layout(), source, draw=draw)
    elif cmd == "hotkey" and not rest:
        print(json.dumps(json.loads(call("GetState")[0])["hotkey"], indent=1))
    elif cmd == "hotkey":
        call("SetHotkey", "(a(sy(yyy)(yyy)ss))", [hotkey_state(shlex.split(s)) for s in rest])
    elif cmd in ("on", "off"):
        call("SetEnabled", "(b)", cmd == "on")
    else:
        raise SystemExit(f"unknown command {cmd!r}; see alienfix --help")


if __name__ == "__main__":
    main()
