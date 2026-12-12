#!/usr/bin/env python3
"""Generate keyboard drawings (data/chassis/) and key maps (data/profiles/)
for per-key models from the alienfx-tools community map.

    tools/import_layouts.py <alienfx-tools checkout>

Source (facts only: key names, LED ids, grid cells): T-Troll/alienfx-tools,
alienrgb-gui/Mappings/devices.csv (MIT). Each model there has a key grid;
every grid cell is one key unit, so key sizes are grid cells, not measured.
A key covering cells in several grid rows (Num +, Num Enter) gets one
rectangle per row. Rows with no key are dropped; a top row of Esc and F keys
is drawn half height, as on these laptops.

The m15 R7 (camera-measured) and m17 R4 (converted earlier, spot-checked)
drawings are not generated here.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSV = "alienrgb-gui/Mappings/devices.csv"
SOURCE = "alienfx-tools devices.csv (MIT), community key grid; converted, key sizes are grid cells, not measured"

# model id -> (devices.csv section, chassis id, drawing name)
MODELS = {
    "alienware-area-51m-r2-m17r3-r4": (
        "Alienware Area-51m R2/m17R3/R4",
        "alienware-area-51m-r2-m17r3",
        "Area-51m R2, m17 R3",
    ),
    "alienware-m15r3-r4": ("Alienware m15R3/R4", "alienware-m15r3-r4", "Alienware m15 R3, R4"),
    "alienware-m16r1": ("Alienware m16R1", "alienware-m16r1", "Alienware m16 R1"),
    "alienware-m16r2-us": ("Alienware m16R2 (US)", "alienware-m16r2-us", "Alienware m16 R2 (US)"),
    "alienware-m17r5": ("Alienware m17R5", "alienware-m17r5", "Alienware m17 R5"),
    "alienware-m18": ("Alienware m18", "alienware-m18", "Alienware m18"),
    "alienware-m18r1": ("Alienware m18R1", "alienware-m18r1", "Alienware m18 R1"),
    "alienware-m18r2": ("Alienware m18R2", "alienware-m18r2", "Alienware m18 R2"),
    "alienware-x17-r1": ("Alienware x17 R1", "alienware-x17-r1", "Alienware x17 R1"),
    "area-51m-r1": ("Area 51m R1", "area-51m-r1", "Area-51m R1"),
}

# normalized source label -> (key name, legend); sided keys resolved by position
NAMES = {
    "esc": ("ESC", "Esc"),
    "f0": ("F10", "F10"),
    "home": ("HOME", "Home"),
    "end": ("END", "End"),
    "delete": ("DELETE", "Del"),
    "del": ("DELETE", "Del"),
    "grave": ("GRAVE", "`"),
    "backtick": ("GRAVE", "`"),
    "`": ("GRAVE", "`"),
    "~": ("GRAVE", "`"),
    "-": ("MINUS", "-"),
    "=": ("EQUAL", "="),
    "backspace": ("BACKSPACE", "⌫"),
    "tab": ("TAB", "Tab"),
    "[": ("LEFTBRACE", "["),
    "]": ("RIGHTBRACE", "]"),
    "\\": ("BACKSLASH", "\\"),
    "capslock": ("CAPSLOCK", "Caps"),
    "caps lock": ("CAPSLOCK", "Caps"),
    ";": ("SEMICOLON", ";"),
    "'": ("APOSTROPHE", "'"),
    "singlequote": ("APOSTROPHE", "'"),
    "enter": ("ENTER", "Enter"),
    ",": ("COMMA", ","),
    ".": ("DOT", "."),
    "/": ("SLASH", "/"),
    "fn": ("FN", "Fn"),
    "space": ("SPACE", ""),
    "spacebar": ("SPACE", ""),
    "up": ("UP", "↑"),
    "up arrow": ("UP", "↑"),
    "down": ("DOWN", "↓"),
    "down arrow": ("DOWN", "↓"),
    "left arrow": ("LEFT", "←"),
    "right arrow": ("RIGHT", "→"),
    "page up": ("PAGEUP", "PgUp"),
    "pgup": ("PAGEUP", "PgUp"),
    "page down": ("PAGEDOWN", "PgDn"),
    "pgdown": ("PAGEDOWN", "PgDn"),
    "num": ("NUMLOCK", "Num"),
    "num lock": ("NUMLOCK", "Num"),
    "num /": ("KPSLASH", "/"),
    "num *": ("KPASTERISK", "*"),
    "num -": ("KPMINUS", "-"),
    "num +": ("KPPLUS", "+"),
    "num .": ("KPDOT", "."),
    "num del": ("KPDOT", "."),
    "num del .": ("KPDOT", "."),
    "num enter": ("KPENTER", "Ent"),
    "macro a": ("MACRO1", "A"),
    "macro b": ("MACRO2", "B"),
    "macro c": ("MACRO3", "C"),
    "macro d": ("MACRO4", "D"),
    "mute": ("MUTE", "🔇"),
    "vol x": ("MUTE", "🔇"),
    "mic": ("MICMUTE", "Mic"),
    "mic mute": ("MICMUTE", "Mic"),
    "microphone": ("MICMUTE", "Mic"),
    "vol +": ("VOLUMEUP", "Vol+"),
    "vol+": ("VOLUMEUP", "Vol+"),
    "vol up": ("VOLUMEUP", "Vol+"),
    "volumeup": ("VOLUMEUP", "Vol+"),
    "vol -": ("VOLUMEDOWN", "Vol−"),
    "vol-": ("VOLUMEDOWN", "Vol−"),
    "vol down": ("VOLUMEDOWN", "Vol−"),
    "volumedn": ("VOLUMEDOWN", "Vol−"),
    "win lock": ("WINLOCK", "Win🔒"),
    "winlock": ("WINLOCK", "Win🔒"),
    "windows lock": ("WINLOCK", "Win🔒"),
    **{f"f{i}": (f"F{i}", f"F{i}") for i in range(1, 13)},
    **{str(i): (str(i), str(i)) for i in range(10)},
    **{f"num {i}": (f"KP{i}", str(i)) for i in range(10)},
    **{c.lower(): (c, c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
}
SIDED = {  # label -> name stem; LEFT/RIGHT from the key's side of the keyboard
    "shift": "SHIFT",
    "ctrl": "CTRL",
    "alt": "ALT",
    "windows": "META",
    "win": "META",
}
LEGEND = {"SHIFT": "Shift", "CTRL": "Ctrl", "ALT": "Alt", "META": "Win"}
NO_KEYCODE = {"FN", "MACRO1", "MACRO2", "MACRO3", "MACRO4", "WINLOCK"}


def fields(line):
    return line.strip().rstrip(",").strip()[1:-1].split("','")


def sections(path):
    """{section: (grids {index: (cols, rows, name)}, keys [(id, label, [(grid, cell)])])}.
    A section listed twice keeps the copy with more keys."""
    out, cur, group = {}, None, None
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        f = fields(line)
        if f[0] == "3":
            cur = ({}, [])
            out.setdefault(f[1], []).append(cur)
            group = None
        elif cur is None:
            continue
        elif f[0] == "2":
            cur[0][int(f[1])] = (int(f[2]), int(f[3]), f[4])
        elif f[0] == "0":
            group = f[1]
        elif f[0] == "1" and group == "3426":  # 3426: the keyboard's light group
            cells = [
                (int(f[i]), int(f[i + 1])) for i in range(4, len(f) - 1, 2) if f[i].isdigit() and f[i + 1].isdigit()
            ]
            cur[1].append((int(f[1]), f[3], cells))
    return {k: max(v, key=lambda sec: sum(bool(c) for _i, _l, c in sec[1])) for k, v in out.items()}


MULTI_LED = {
    "shift",
    "left shift",
    "right shift",
    "space",
    "backspace",
    "caps lock",
    "left windows",
    "num 0",
    "num enter",
}


def norm(label):
    s = label.strip().strip('"').strip().lower()
    s = re.sub(r"^(l|r)(shift|ctrl|alt)$", lambda m: ("left " if m[1] == "l" else "right ") + m[2], s)
    m = re.match(r"^(.*\S)\s+[12]$", s)  # "Shift 1", "Space 2": one key, several LEDs
    if m and m[1] in MULTI_LED:
        s = m[1]
    return s.replace("left windows", "left win").replace("right windows", "right win")


def name_of(label, x_mid, width):
    s = norm(label)
    if s in NAMES:
        return NAMES[s]
    m = re.match(r"^(left|right)? ?(shift|ctrl|alt|win|windows)$", s)
    if m:
        stem = SIDED[m[2]]
        side = (m[1] or ("left" if x_mid < width / 2 else "right")).upper()
        return f"{side}{stem}", LEGEND[stem]
    if s == "left":
        return "LEFT", "←"
    if s == "right":
        return "RIGHT", "→"
    return None  # "Unknown key", "Light 104": a lit key the map does not name


def build(section, tid, title, data, by_id=None):
    """by_id: {LED id: key name} from the other maps, for keys this map does not name
    (the m17 R5 map calls its Right Shift, id 94 everywhere else, "Unknown key")."""
    grids, raw = data[section]
    counts = {}
    for _lid, _label, cells in raw:
        for g, _c in cells:
            counts[g] = counts.get(g, 0) + 1
    gid = max(counts, key=counts.get)  # the grid the keys are drawn on
    cols, _rows, _gname = grids[gid]
    unit = 1.0 if cols <= 24 else 16.0 / cols  # m15 R3/R4: a 64-column grid of quarter keys
    keys, unnamed = {}, set()  # name -> {"legend", "ids", "cells" {(row, col)}}
    for lid, label, cells in raw:
        mine = {(c // cols, c % cols) for g, c in cells if g == gid}
        if not mine:
            continue
        xs = [c for _r, c in mine]
        got = name_of(label, (min(xs) + max(xs) + 1) / 2, cols)
        if (got is None or got[0] in keys) and (by_id or {}).get(lid) and by_id[lid][0] not in keys:
            got = by_id[lid]  # unnamed, or a name already used (the m17 R5 map calls its Right arrow "D")
        if got is None:
            got = (f"LED{lid}", "")
            unnamed.add(got[0])
        k = keys.setdefault(got[0], {"legend": got[1], "ids": [], "cells": set()})
        k["ids"].append(lid)
        k["cells"] |= mine
    taken = {}
    for name, k in keys.items():  # a cell claimed twice keeps its first key
        k["cells"] = {c for c in k["cells"] if taken.setdefault(c, name) == name}
    rows = sorted({r for k in keys.values() for r, _c in k["cells"]})
    # A grid row holding less than half a row of keys (the arrows under Page
    # Up / Up / Page Down) is the lower half of the row above: both are drawn
    # half height, and the keys above with nothing under them reach down.
    width_of = {r: sum(1 for k in keys.values() for rr, _c in k["cells"] if rr == r) for r in rows}
    lower = {r for r in rows[1:] if r - 1 in rows and width_of[r] < cols / 2}
    for r in lower:
        below = {c for k in keys.values() for rr, c in k["cells"] if rr == r}
        for k in keys.values():
            k["cells"] |= {(r, c) for rr, c in list(k["cells"]) if rr == r - 1 and c not in below}
    fn_row = (
        rows[0] if any(n in keys and any(r == rows[0] for r, _c in keys[n]["cells"]) for n in ("ESC", "F1")) else None
    )
    top, y = {}, 0.0
    for r in rows:
        h = 0.5 if r == fn_row or r in lower or r + 1 in lower else 1.0
        top[r] = (y, h)
        y += h
    rects, no_led = [], []
    for r in rows:
        runs = []  # [start, end, name] per run of cells
        for name, k in keys.items():
            xs = sorted(c for rr, c in k["cells"] if rr == r)
            for x in xs:
                if runs and runs[-1][2] == name and runs[-1][1] == x:
                    runs[-1][1] = x + 1
                else:
                    runs.append([x, x + 1, name])
        runs.sort()
        filled = []
        for i, run in enumerate(runs):  # close gaps so every row spans the keyboard
            start = filled[-1][1] if filled else 0
            gap = run[0] - start
            if gap >= 3 and (r == rows[-1] or r + 1 in lower) and "SPACE" not in keys:
                filled.append([start, run[0], "SPACE"])  # a space bar without its own LED
                if "SPACE" not in no_led:
                    no_led.append("SPACE")
            elif gap > 0 and filled:
                filled[-1][1] = run[0]
            else:
                run[0] = start
            filled.append(run)
            if i == len(runs) - 1:
                run[1] = cols
        for x0, x1, name in filled:
            legend = "" if name == "SPACE" else keys[name]["legend"]
            rects.append(
                {
                    "name": name,
                    "legend": legend,
                    "x": round(x0 * unit, 3),
                    "y": top[r][0],
                    "w": round((x1 - x0) * unit, 3),
                    "h": top[r][1],
                }
            )
    template = {
        "id": tid,
        "name": f"{title} (community map)",
        "dmi_product": [],
        "layout": "us",
        "verified": False,
        "note": "Converted from the alienfx-tools community key grid: key sizes are grid cells, not measured; "
        "keys and LED ids are as that map gives them, not checked on this model."
        + (" Blank keys are lit keys the map does not name." if unnamed else ""),
        "width": round(cols * unit, 3),
        "height": y,
        "no_led": no_led,
        "no_keycode": sorted((NO_KEYCODE | unnamed) & set(keys)),
        "keys": rects,
    }
    seen, prof = set(), {}
    for name, k in keys.items():
        ids = [i for i in dict.fromkeys(k["ids"]) if i not in seen and 0 <= i <= 254][:4]
        seen.update(ids)
        if ids:
            prof[name] = sorted(ids)
    profile = {
        "version": 1,
        "name": f"{title} (alienfx-tools map)"[:60],
        "chassis": tid,
        "method": "blink",
        "keys": prof,
    }
    return template, profile


def write(path, obj):
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def main(checkout):
    data = sections(Path(checkout) / CSV)
    votes = {}
    for section, _tid, _title in MODELS.values():
        for lid, label, _cells in data[section][1]:
            got = name_of(label, 0, 20)
            if got and not got[0].startswith(("LEFT", "RIGHT")) or got and norm(label).startswith(("left", "right")):
                votes.setdefault(lid, {}).setdefault(got, 0)
                votes[lid][got] += 1
    by_id = {lid: max(v, key=v.get) for lid, v in votes.items()}
    for model_id, (section, tid, title) in MODELS.items():
        template, profile = build(section, tid, title, data, by_id)
        write(ROOT / "data" / "chassis" / f"{tid}.json", template)
        write(ROOT / "data" / "profiles" / f"{tid}.json", profile)
        mpath = ROOT / "data" / "models" / f"{model_id}.json"
        model = json.loads(mpath.read_text(encoding="utf-8"))
        model["keyboard"]["chassis"] = [tid]
        write(mpath, model)
        print(f"{model_id}: {len(profile['keys'])} keys, {template['width']}x{template['height']} u")


if __name__ == "__main__":
    main(sys.argv[1])
