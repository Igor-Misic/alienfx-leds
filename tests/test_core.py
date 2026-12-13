"""Unit tests without hardware: exact bytes of measured sequences, and the
validation boundary. Run: python3 -m unittest discover -s tests"""

import importlib.util
import itertools
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from alienfix import devices, effects, models, protocol, validate
from alienfix.state import State

M15_PROFILE = ROOT / "data/profiles/alienware-m15-r7-azerty.json"
IDS = {i for ids in json.loads(M15_PROFILE.read_text(encoding="utf-8"))["keys"].values() for i in ids}
ZONE_IDS = ["power", "lid", "rear0", "rear1"]


class Protocol(unittest.TestCase):
    def test_custom_mode_matches_sdk_efftype0(self):
        r = protocol.kb_custom_mode()
        self.assertEqual(len(r), 64)
        self.assertEqual(r[:9].hex(" "), "cc 80 01 fe 00 00 01 01 01")

    def test_colors_are_one_based_15_per_packet_with_loop(self):
        pairs = [(i, (i, 0, 255)) for i in range(20)]
        out = protocol.kb_colors(pairs)
        self.assertEqual(len(out), 4)  # 2 ColorSet + 2 Loop
        self.assertEqual(out[0][:7].hex(" "), "cc 8c 02 00 01 00 00")
        self.assertEqual(out[0][4 + 14 * 4], 15)  # 15th entry carries id 14 + 1
        self.assertEqual(out[1][:3].hex(" "), "cc 8c 13")
        self.assertTrue(all(len(r) == 64 for r in out))

    def test_effect_bytes_and_color_count(self):
        w = protocol.kb_effect("wave", 5, (1, 2, 3), (4, 5, 6))
        self.assertEqual(w[:16].hex(" "), "cc 80 03 05 00 00 01 01 01 01 01 02 03 04 05 06")
        b = protocol.kb_effect("breathing", 7, (1, 2, 3), (4, 5, 6))
        self.assertEqual(b[9], 0)  # one color -> n-1 = 0

    def test_brightness_scale(self):
        self.assertEqual(protocol.kb_brightness(100)[4], 255)
        self.assertEqual(protocol.kb_brightness(0)[4], 0)

    def test_power_programs_six_states_on_index_2(self):
        out = protocol.elc_power((10, 20, 30))
        self.assertEqual(len(out), 32)
        self.assertTrue(all(len(r) == 34 and r[0] == 0 for r in out))
        sel = [r for r in out if r[2] == 0x23]
        self.assertEqual({r[6] for r in sel}, {2})
        states = sorted({r[6] for r in out if r[2] == 0x22})
        self.assertEqual(states, list(range(0x5B, 0x61)))

    def test_zone_colors_are_static_actions_grouped_by_color_and_never_send_ff(self):
        pairs = [(0, (1, 1, 1)), (1, (1, 1, 1)), (3, (9, 9, 9))]
        out = protocol.elc_zone_effects([(z, {"name": "static", "c1": c}) for z, c in pairs])
        self.assertFalse([r for r in out if r[2] == 0x27])  # setOneColor leaves effects running
        self.assertEqual(len(out), 7)  # remove, start, 2 x (select + color), finish
        sel = [i for i, r in enumerate(out) if r[2] == 0x23]
        self.assertEqual([out[i][5:9].hex(" ") for i in sel], ["02 00 01 00", "01 03 00 00"])
        self.assertEqual(out[sel[1] + 1][3:11].hex(" "), "00 07 d0 00 fa 09 09 09")
        for r in out:
            self.assertNotEqual(r[1:3], b"\x03\xff")  # 0xFF = flash erase per OpenRGB


class Validation(unittest.TestCase):
    def test_rejects_unknown_ids_and_out_of_range(self):
        with self.assertRaises(validate.Invalid):
            validate.key_colors([(33, 1, 2, 3)], IDS)  # 33 has no LED
        with self.assertRaises(validate.Invalid):
            validate.key_colors([(200, 1, 2, 3)], IDS)
        with self.assertRaises(validate.Invalid):
            validate.key_colors([(0, 256, 0, 0)], IDS)
        with self.assertRaises(validate.Invalid):
            validate.key_colors([(0, 1, 2)], IDS)
        with self.assertRaises(validate.Invalid):
            validate.key_colors([(0, 1, 2, 3)] * 256, IDS)
        self.assertEqual(validate.key_colors([(0, 1, 2, 3)], IDS), {0: (1, 2, 3)})

    def test_names_come_from_closed_tables(self):
        for bad in ("waves", "wave;rm -rf /", "", "WAVE"):
            with self.assertRaises(validate.Invalid):
                validate.effect(bad, 5, (0, 0, 0), (0, 0, 0))
        with self.assertRaises(validate.Invalid):
            validate.zone("fan", ZONE_IDS)
        name = "".join(["w", "a", "v", "e"])  # equal, but not our object
        self.assertIs(
            validate.effect(name, 5, (0, 0, 0), (0, 0, 0))["name"], validate.EFFECTS[validate.EFFECTS.index("wave")]
        )

    def test_tempo_and_percent_bounds(self):
        for t in (0, 31, True):
            with self.assertRaises(validate.Invalid):
                validate.effect("wave", t, (0, 0, 0), (0, 0, 0))
        with self.assertRaises(validate.Invalid):
            validate.percent(101)


class Persistence(unittest.TestCase):
    def test_corrupt_or_hostile_state_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            p.write_text(
                json.dumps(
                    {
                        "brightness": 999,
                        "zones": {"fan": [1, 2, 3], "lid": [1, 2, 300]},
                        "keyboard": {"keys": {"33": [1, 1, 1], "0": [5, 5, 5], "x": 1}},
                    }
                ),
                encoding="utf-8",
            )
            s = State(p, IDS, ZONE_IDS)
            self.assertEqual(s.data["brightness"], 80)
            self.assertNotIn("fan", s.data["zones"])
            self.assertEqual(s.data["zones"]["lid"], [0, 90, 255])
            self.assertEqual(s.data["keyboard"]["keys"], {"0": [5, 5, 5]})
            s.save()
            self.assertEqual(State(p, IDS, ZONE_IDS).data["keyboard"]["keys"], {"0": [5, 5, 5]})


if __name__ == "__main__":
    unittest.main()


class Profiles(unittest.TestCase):
    from alienfix import profile as P

    T = P.load_templates(ROOT / "data/chassis")

    def ok(self, **kw):
        base = {"name": "My PC", "chassis": "alienware-m15-r7-azerty", "keys": {"ESC": [0]}}
        return {**base, **kw}

    def test_shipped_profile_is_valid_and_complete(self):
        p = self.P.validate(json.loads(M15_PROFILE.read_text(encoding="utf-8")), self.T)
        self.assertEqual(len(p["keys"]), 85)
        self.assertNotIn("SPACE", p["keys"])
        m17 = ROOT / "data/profiles/alienware-m17-r4-qwerty-us.json"
        self.assertEqual(len(self.P.validate(json.loads(m17.read_text(encoding="utf-8")), self.T)["keys"]), 103)

    def test_hostile_profiles_are_rejected(self):
        bad = [
            self.ok(chassis="../../etc/passwd"),
            self.ok(name=""),
            self.ok(name="x" * 61),
            self.ok(name="a\nb"),
            self.ok(keys={}),
            self.ok(keys={"NOTAKEY": [1]}),
            self.ok(keys={"ESC": [255]}),
            self.ok(keys={"ESC": [-1]}),
            self.ok(keys={"ESC": [True]}),
            self.ok(keys={"ESC": [1], "F1": [1]}),
            self.ok(keys={"ESC": [1, 2, 3, 4, 5]}),
            self.ok(method="exec"),
        ]
        for b in bad:
            with self.assertRaises(validate.Invalid, msg=repr(b)):
                self.P.validate(b, self.T)
        with self.assertRaises(validate.Invalid):
            self.P.parse("{" * 40000, self.T)

    def test_names_come_back_as_template_strings(self):
        p = self.P.validate(self.ok(keys={"".join("ESC"): [3]}), self.T)
        self.assertEqual(p["keys"], {"ESC": [3]})

    def test_template_rows_are_aligned(self):
        for t in self.T.values():
            rows = {}
            for k in t["keys"]:
                rows.setdefault(k["y"], []).append(k)
            for y, ks in rows.items():
                ks.sort(key=lambda k: k["x"])
                self.assertAlmostEqual(sum(k["w"] for k in ks), t["width"], msg=(t["id"], y))
                for a, b in itertools.pairwise(ks):
                    self.assertAlmostEqual(a["x"] + a["w"], b["x"], msg=(t["id"], a["name"]))
                self.assertEqual(len({k["h"] for k in ks}), 1)

    def test_layout_positions_come_from_the_template(self):
        prof = self.P.validate(self.ok(keys={"ESC": [0], "BACKSPACE": [34, 35]}), self.T)
        lay = self.P.layout(prof, self.T[prof["chassis"]])
        self.assertEqual(lay["keys"]["34"]["u"], lay["keys"]["35"]["u"])
        self.assertEqual(lay["keys"]["0"]["v"], 0.25)
        self.assertIn("SPACE", lay["ghosts"])


class Effects(unittest.TestCase):
    E = effects

    POS: ClassVar[dict] = {0: (0.5, 0.25), 1: (8.0, 2.0), 2: (15.5, 5.0)}

    def test_software_renderers_stay_in_range_and_cover_every_key(self):
        for name in self.E.SOFTWARE:
            r = self.E.renderer(name)
            for t in (0, 0.37, 5.2):
                f = r(self.POS, 16, t, 5, (255, 0, 10), (0, 30, 255))
                self.assertEqual(set(f), set(self.POS), name)
                for c in f.values():
                    self.assertTrue(all(isinstance(x, int) and 0 <= x <= 255 for x in c), (name, c))

    def test_morph_and_rainbow_are_periodic(self):
        p = self.E.period(5)
        self.assertEqual(self.E.morph(self.POS, 16, 0, 5, (255, 0, 0), (0, 0, 255))[0], (255, 0, 0))
        self.assertEqual(self.E.morph(self.POS, 16, p, 5, (255, 0, 0), (0, 0, 255))[0], (0, 0, 255))
        a = self.E.rainbow(self.POS, 16, 1.0, 5)
        b = self.E.rainbow(self.POS, 16, 1.0 + p, 5)
        for k in a:  # equal up to float rounding
            self.assertTrue(all(abs(x - y) <= 1 for x, y in zip(a[k], b[k], strict=True)), (a[k], b[k]))

    def test_gradient_goes_left_to_right(self):
        f = self.E.gradient(self.POS, 16, 0, 5, (255, 0, 0), (0, 0, 255))
        self.assertGreater(f[0][0], f[2][0])
        self.assertLess(f[0][2], f[2][2])

    def test_matrix_drop_falls_with_a_fading_trail(self):
        col = {v: (3.0, float(v)) for v in range(6)}  # one column, rows 0..5
        m, green, black = self.E.Matrix(seed=1), (0, 255, 0), (0, 0, 0)
        speed = 6 / self.E.period(5)  # top to bottom in one period
        m.drops = [(3.0, 0.0)]
        m.last = t = (m.LEAD + 2) / speed  # the head is on row 2; no new drops (dt = 0)
        f = m(col, 16, t, 5, green, black)
        self.assertEqual(f[2][1], 255)  # the head: full c1, toward white
        self.assertGreater(f[2][0], 0)
        self.assertTrue(black < f[1] < green)  # trail above the head, plain c1 fading
        self.assertEqual(f[1][0], 0)
        self.assertEqual((f[3], f[4]), (black, black))  # not reached yet
        m.last = t = (m.LEAD + 4.5) / speed
        f = m(col, 16, t, 5, green, black)
        self.assertEqual((f[0], f[1]), (black, black))  # trail has passed
        self.assertTrue(f[3] < f[4])

    def test_matrix_on_a_zone_is_one_drop_per_loop(self):
        green, black = (0, 255, 0), (0, 0, 0)
        frames = self.E.chassis_frames("matrix", green, black)
        self.assertEqual(frames[0], green)  # on the shared clock: flashes at the start of the loop
        self.assertEqual((len(frames), frames.count(black)), (6, 3))
        self.assertEqual(self.E.chassis_loop("matrix", 5), self.E.period(5))  # a drop's fall

    def test_matrix_drops_one_under_the_power_button_each_period(self):
        pos = {0: (0.5, 0.25), 1: (19.5, 0.25)}
        m, p = self.E.Matrix(seed=1), self.E.period(5)
        m.DENSITY = 0  # only the synced drops
        for t in (0.0, p * 0.5, p * 1.01):
            m(pos, 20, t, 5, (0, 255, 0), (0, 0, 0))
        self.assertEqual([round(s, 6) for u, s in m.drops if u == 19.5], [0.0, round(p, 6)])

    def test_every_keyboard_effect_can_be_redrawn(self):
        for name in validate.EFFECTS:
            if name == "static":
                continue
            r = self.E.any_renderer(name)
            for t in (0, 0.37, 5.2):
                f = r(self.POS, 16, t, 5, (255, 0, 10), (0, 30, 255))
                self.assertEqual(set(f), set(self.POS), name)
                for c in f.values():
                    self.assertTrue(all(isinstance(x, int) and 0 <= x <= 255 for x in c), (name, c))

    def test_wave_lookalike_loops_with_the_measured_period(self):
        p = self.E.period(4)  # measured: 0.6 s x tempo
        self.assertEqual(
            self.E.wave(self.POS, 16, 1.0, 4, (255, 0, 0), (0, 0, 255)),
            self.E.wave(self.POS, 16, 1.0 + p, 4, (255, 0, 0), (0, 0, 255)),
        )


class Ripple(unittest.TestCase):
    E = effects
    from alienfix import keycodes as K

    def test_speed_sets_where_the_ring_is(self):
        E = self.E  # after 0.5 s: 2 keys out at 4 u/s, 5 at 10 u/s
        self.assertGreater(E.ripple_intensity(2.0, 0.5, speed=4), 0.5)
        self.assertEqual(E.ripple_intensity(5.0, 0.5, speed=4), 0.0)
        self.assertGreater(E.ripple_intensity(5.0, 0.5, speed=10), 0.4)
        self.assertEqual(E.ripple_intensity(2.0, 0.5, speed=10), 0.0)

    def test_the_ring_always_reaches_the_same_distance(self):
        E = self.E
        for speed in E.RIPPLE_SPEEDS:
            life = E.Ripple(0, 0, 0, (1, 1, 1), speed).life
            self.assertAlmostEqual(speed * life, E.RIPPLE_REACH)
            self.assertEqual(E.ripple_intensity(E.RIPPLE_REACH, life, speed), 0.0)

    def test_ripple_paints_over_the_current_effect(self):
        E = self.E
        pos = {0: (0.0, 0.0), 1: (12.0, 0.0)}
        base = E.gradient(pos, 12, 0, 5, (255, 0, 0), (0, 0, 255))
        out = E.ripple_over(base, [E.Ripple(0.0, 0.0, 0.0, (0, 255, 0), speed=10)], 0.0, pos)
        self.assertEqual(out[0], (0, 255, 0))  # under the ring: the ripple color
        self.assertEqual(out[1], (0, 0, 255))  # elsewhere: the effect untouched

    def test_ripple_validation(self):
        r = validate.ripple(True, (1, 2, 3), 12, "color", (4, 5, 6))
        self.assertEqual(
            r, {"enabled": True, "color": [1, 2, 3], "speed": 12, "under": "color", "background": [4, 5, 6]}
        )
        for bad in (
            (1, (1, 2, 3), 12, "effect", (0, 0, 0)),
            (True, (1, 2, 3), 1, "effect", (0, 0, 0)),
            (True, (1, 2, 3), 41, "effect", (0, 0, 0)),
            (True, (1, 2, 3), 10, "x", (0, 0, 0)),
            (True, (1, 2, 300), 10, "effect", (0, 0, 0)),
        ):
            with self.assertRaises(validate.Invalid):
                validate.ripple(*bad)

    def test_ripple_settings_are_saved_and_off_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            s = State(p, IDS, ZONE_IDS)
            self.assertFalse(s.data["ripple"]["enabled"])
            s.data["ripple"] = validate.ripple(True, (9, 9, 9), 25, "color", (1, 1, 1))
            s.save()
            self.assertEqual(State(p, IDS, ZONE_IDS).data["ripple"]["speed"], 25)
            self.assertTrue(State(p, IDS, ZONE_IDS).data["ripple"]["enabled"])
            p.write_text(json.dumps({"ripple": {"enabled": True, "speed": 99}}), encoding="utf-8")  # hostile: ignored
            self.assertFalse(State(p, IDS, ZONE_IDS).data["ripple"]["enabled"])

    def test_only_key_presses_are_kept(self):
        K = self.K

        def ev(typ, code, value):
            return K.EVENT.pack(0, 0, typ, code, value)

        data = ev(4, 4, 30) + ev(1, 30, 1) + ev(0, 0, 0) + ev(1, 30, 2) + ev(1, 30, 0) + ev(1, 57, 1)
        self.assertEqual(K.presses(data), [30, 57])  # no repeat, no release, no scan code

    def test_only_the_builtin_keyboard_is_read(self):
        K = self.K
        letters = 1 << 30 | 1 << 44 | 1 << 57

        def dev(root, n, bus, vid, pid, keys):
            d = Path(root, "class/input", f"event{n}", "device")
            (d / "id").mkdir(parents=True)
            (d / "capabilities").mkdir()
            for name, v in (("bustype", bus), ("vendor", vid), ("product", pid)):
                (d / "id" / name).write_text(f"{v:04x}\n", encoding="utf-8")
            (d / "capabilities/key").write_text(f"{keys:x} 0\n" if keys > 1 << 64 else f"{keys:x}\n", encoding="utf-8")

        with tempfile.TemporaryDirectory() as root:
            dev(root, 2, 0x11, 1, 1, letters)  # laptop i8042 keyboard
            dev(root, 10, 0x03, 0x0D62, 0xDABC, letters)  # the per-key lighting keyboard
            dev(root, 11, 0x03, 0x046D, 0xC31C, letters)  # external USB keyboard
            dev(root, 12, 0x03, 0x0D62, 0xDABC, 1 << 113)  # same device, media keys only
            self.assertEqual(K.builtin_keyboards("0d62:dabc", root), ["/dev/input/event10", "/dev/input/event2"])
            self.assertEqual(K.builtin_keyboards(None, root), ["/dev/input/event2"])

    def test_lighting_key_devices(self):
        K = self.K
        light = 1 << K.KEY_KBDILLUMTOGGLE

        def dev(root, n, bus, keys):
            d = Path(root, "class/input", f"event{n}", "device")
            (d / "id").mkdir(parents=True)
            (d / "capabilities").mkdir()
            (d / "id/bustype").write_text(f"{bus:04x}\n", encoding="utf-8")
            words = " ".join(f"{keys >> 64 * i & (1 << 64) - 1:x}" for i in reversed(range(4)))
            (d / "capabilities/key").write_text(words + "\n", encoding="utf-8")

        with tempfile.TemporaryDirectory() as root:
            dev(root, 3, 0x11, light | 1 << 30)  # laptop i8042 keyboard, hotkey mapped
            dev(root, 9, 0x19, light)  # platform hotkey device
            dev(root, 10, 0x19, 1 << 113)  # platform device without it
            dev(root, 11, 0x03, light)  # external USB keyboard: never read
            self.assertEqual(K.light_key_devices(None, root), ["/dev/input/event3", "/dev/input/event9"])


class Hotkey(unittest.TestCase):
    OFF = ("off", 7, (255, 255, 255), (0, 0, 0), "speakers", "pulse")
    RED = ("static", 7, (128, 0, 0), (0, 0, 0), "speakers", "pulse")

    def test_validation(self):
        show = ("lightshow", 9, (1, 2, 3), (4, 5, 6), "mic", "mirror")
        on, last = ("on", *self.OFF[1:]), ("last", *self.OFF[1:])
        states = validate.hotkey([self.OFF, self.RED, show, on, last])
        self.assertEqual([s["name"] for s in states], ["off", "static", "lightshow", "on", "last"])
        self.assertEqual((states[2]["source"], states[2]["style"], states[2]["c1"]), ("mic", "mirror", [1, 2, 3]))
        for bad in (
            [self.OFF],  # at least two
            [self.OFF] * 9,  # at most eight
            [self.OFF, ("plasma", 7, (0, 0, 0), (0, 0, 0), "speakers", "pulse")],
            [self.OFF, ("wave", 0, (0, 0, 0), (0, 0, 0), "speakers", "pulse")],
            [self.OFF, ("wave", 7, (0, 0, 0), (0, 0, 0), "radio", "pulse")],
            [self.OFF, ("lightshow", 7, (0, 0, 0), (0, 0, 0), "mic", "disco")],
            [self.OFF, ("static", 7, (0, 0, 0))],
            "off static",
        ):
            with self.assertRaises(validate.Invalid):
                validate.hotkey(bad)
        with self.assertRaises(validate.Invalid):  # not on this keyboard (zone keyboard: no sound effects)
            validate.hotkey([self.OFF, ("analyzer", 7, (0, 0, 0), (0, 0, 0), "mic", "pulse")], allowed=("static",))
        validate.hotkey([self.OFF, ("last", *self.OFF[1:])], allowed=("static",))  # on, last: any keyboard

    def test_default_is_off_and_on_as_set(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "state.json")
            p.write_text(json.dumps({"keyboard": {"base": [128, 0, 0]}}), encoding="utf-8")
            hk = State(p, IDS, ZONE_IDS).data["hotkey"]
            self.assertEqual([s["name"] for s in hk["states"]], ["off", "on"])  # colors and effect untouched
            self.assertEqual(hk["current"], 1)  # lighting on: that state is showing
            p.write_text(json.dumps({"enabled": False}), encoding="utf-8")
            self.assertEqual(State(p, IDS, ZONE_IDS).data["hotkey"]["current"], 0)

    def test_saved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "state.json")
            s = State(p, IDS, ZONE_IDS)
            s.data["hotkey"] = {"states": validate.hotkey([self.OFF, self.RED, self.RED]), "current": 2}
            s.save()
            hk = State(p, IDS, ZONE_IDS).data["hotkey"]
            self.assertEqual((len(hk["states"]), hk["current"]), (3, 2))
            for junk in ({"states": [{"name": "rm -rf"}]}, {"action": "lights"}, {"states": "x", "current": 1}):
                p.write_text(json.dumps({"hotkey": junk}), encoding="utf-8")
                self.assertEqual([x["name"] for x in State(p, IDS, ZONE_IDS).data["hotkey"]["states"]], ["off", "on"])
            p.write_text(
                json.dumps(
                    {"hotkey": {"states": [dict(zip(validate.HOTKEY_FIELDS, self.OFF, strict=True))] * 2, "current": 7}}
                ),
                encoding="utf-8",
            )
            self.assertEqual(State(p, IDS, ZONE_IDS).data["hotkey"]["current"], 0)  # out of range
            self.assertFalse(json.loads(State(p, IDS, ZONE_IDS).public(False, {}))["hotkey"]["available"])

    def test_light_show_styles_match(self):
        if importlib.util.find_spec("numpy") is None:
            self.skipTest("numpy not installed")
        from alienfix import lightshow

        self.assertEqual(set(validate.LIGHTSHOW_STYLES), set(lightshow.STYLES))

    def test_command_line(self):
        from alienfix import cli

        self.assertEqual(cli.hotkey_state(["off"])[0], "off")
        self.assertEqual(cli.hotkey_state(["static", "#800000"])[2], (128, 0, 0))
        self.assertEqual(
            cli.hotkey_state(["lightshow", "--mic", "--style", "mirror"]),
            ("lightshow", 7, (255, 255, 255), (0, 0, 0), "mic", "mirror"),
        )
        self.assertEqual(
            cli.hotkey_state(["matrix", "--tempo", "4", "#00ff00", "#000000"]),
            ("matrix", 4, (0, 255, 0), (0, 0, 0), "speakers", "pulse"),
        )


class HotkeyPresses(unittest.TestCase):
    """The service side of Fn + F12, with fake hardware, bus and workers."""

    def daemon(self, names, current=0, enabled=True):
        from alienfix import daemon

        class Bus:
            def __init__(self):
                self.signals = []

            def emit_signal(self, _dest, _path, _iface, name, params):
                self.signals.append((name, params.unpack() if params else None))

        class Worker:
            def __init__(self):
                self.jobs = []

            def request(self, **job):
                self.jobs.append(job)

        self.tmp = tempfile.TemporaryDirectory()
        d = daemon.Daemon.__new__(daemon.Daemon)
        d.hw = type("Hw", (), {"presence": lambda self: {"usb": ()}})()
        d.models, d.model_path, d.fx_epoch = models.load(ROOT / "data/models"), Path("/nonexistent"), None
        d.dmi_product = lambda: "Alienware m17 R4"
        d._load_model()
        d.lock, d.conn, d.kb_worker, d.elc_worker = threading.Lock(), Bus(), Worker(), Worker()
        d.live_owner, d.power_shown = None, threading.Event()
        d._sync_keys = lambda: None
        d._light_key_present = lambda: True
        d.state = State(Path(self.tmp.name) / "s.json", [], d.zone_ids)
        d.state.data["enabled"] = enabled
        d.state.data["hotkey"] = {
            "states": validate.hotkey([(n, 7, (128, 0, 0), (0, 0, 0), "speakers", "pulse") for n in names]),
            "current": current,
        }
        return d

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_press_after_switching_the_lights_elsewhere_changes_something(self):
        d = self.daemon(["off", "on"], current=1, enabled=False)  # lights switched off in the app
        d._on_hotkey()
        self.assertTrue(d.state.data["enabled"])  # first press: on, not "off" again
        self.assertEqual(d.state.data["hotkey"]["current"], 1)
        self.assertEqual(d.conn.signals[-1], ("HotkeyPressed", (1,)))

    def test_lights_off_and_on_ask_the_keyboard_to_wait_for_the_button(self):
        d = self.daemon(["off", "on"], current=1)
        d._on_hotkey()
        self.assertFalse(d.state.data["enabled"])
        self.assertTrue(d.kb_worker.jobs[-1]["sync"])

    def test_a_state_this_keyboard_lacks_turns_the_lights_on(self):
        d = self.daemon(["off", "matrix"], current=0, enabled=False)
        d._keyboard_effects = lambda: ["static"]  # e.g. after a model change
        d._on_hotkey()
        self.assertTrue(d.state.data["enabled"])
        self.assertEqual(d.state.data["keyboard"]["mode"], "static")  # not set to matrix

    def test_set_hotkey_keeps_now_on_the_same_state(self):
        d = self.daemon(["off", "on", "static"], current=2)
        keep = [(n, 7, (128, 0, 0), (0, 0, 0), "speakers", "pulse") for n in ("on", "static")]
        d.m_SetHotkey(None, keep)  # "off", before the current state, removed
        self.assertEqual(d.state.data["hotkey"]["current"], 1)

    def test_current_must_be_a_number(self):
        p = Path(self.daemon(["off", "on"]).state.path)
        on = dict(zip(validate.HOTKEY_FIELDS, ("on", 7, [0, 0, 0], [0, 0, 0], "speakers", "pulse"), strict=True))
        p.write_text(json.dumps({"hotkey": {"states": [on, on], "current": True}}), encoding="utf-8")
        self.assertIs(type(State(p, IDS, ZONE_IDS).data["hotkey"]["current"]), int)


class LiveFrames(unittest.TestCase):
    def test_lights_off_merged_with_a_live_frame_still_darkens_the_keyboard(self):
        from alienfix import daemon

        calls = []
        hw = type(
            "Hw",
            (),
            {
                "keyboard_frame": lambda self, pairs, enter_custom=False: calls.append("frame"),
                "keyboard_static": lambda self, colors, bright: calls.append(("static", bright)),
            },
        )()
        d = daemon.Daemon.__new__(daemon.Daemon)
        d.kb_type, d.hw, d.lock, d.live_owner, d.live_colors = "per-key", hw, threading.Lock(), ":1.5", {}
        d.power_shown, d.live_frames, d.soft_on = threading.Event(), 0, False
        d.power_shown.set()
        d._soft = lambda data: False
        with tempfile.TemporaryDirectory() as tmp:
            d.state = State(Path(tmp) / "s.json", [1, 2], [])
            d.state.data["enabled"] = False
            d._apply_keyboard({"frame": {1: (0, 255, 0)}, "full": True, "sync": True})
        self.assertEqual(calls, [("static", 0)])  # dark; the frame is not drawn while off


class ZoneEffects(unittest.TestCase):
    def test_zone_effect_validation(self):
        for bad in (("plasma", 5), ("pulse", 0), ("pulse;x", 5), ("", 5)):
            with self.assertRaises(validate.Invalid):
                validate.zone_effect(bad[0], bad[1], (1, 2, 3), (4, 5, 6))
        e = validate.zone_effect("morph", 5, (1, 2, 3), (4, 5, 6))
        self.assertIs(e["name"], validate.ZONE_EFFECTS[2])

    def test_zone_action_bytes(self):
        acts = protocol.v4_actions({"name": "morph", "tempo": 5, "c1": (1, 2, 3), "c2": (4, 5, 6)})
        # 6 s loop (2 periods of 3 s): two 3000 ms steps, tempo 300 capped at 250
        self.assertEqual(acts, [[2, 0x0B, 0xB8, 0, 250, 1, 2, 3], [2, 0x0B, 0xB8, 0, 250, 4, 5, 6]])
        out = protocol.elc_zone_effects([(3, {"name": "pulse", "tempo": 2, "c1": (9, 9, 9), "c2": (0, 0, 0)})])
        self.assertEqual(out[2][:7].hex(" "), "00 03 23 01 00 01 03")
        self.assertEqual(out[3][:11].hex(" "), "00 03 24 01 04 b0 00 78 09 09 09")  # 1200 ms, tempo 120
        self.assertTrue(all(len(r) == 34 for r in out))

    def test_power_static_unchanged_and_effect_used_for_every_state(self):
        base = protocol.elc_power((10, 20, 30))
        self.assertEqual(
            base, protocol.elc_power((10, 20, 30), {"name": "static", "tempo": 7, "c1": (10, 20, 30), "c2": (0, 0, 0)})
        )
        fx = protocol.elc_power((10, 20, 30), {"name": "pulse", "tempo": 7, "c1": (10, 20, 30), "c2": (0, 0, 0)})
        self.assertEqual(sum(1 for r in fx if r[2] == 0x24 and r[3] == 1), 6)

    def test_keyboard_effects_become_chassis_loops(self):
        red, blue = (255, 0, 0), (0, 0, 255)
        self.assertIsNone(effects.chassis_frames("pulse", red, blue))
        self.assertIsNone(effects.chassis_loop("gradient", 5))
        breath = effects.chassis_frames("breathing", red, blue)
        self.assertEqual(breath[0], (0, 0, 0))  # starts dark, like the keyboard's breathing
        self.assertEqual(breath[3], red)
        wheel = effects.chassis_frames("spectrum", red, blue)
        self.assertEqual(wheel[:3], [red, (255, 255, 0), (0, 255, 0)])
        rainbow = effects.chassis_frames("rainbow", red, blue)
        self.assertEqual(rainbow[:3], [red, (255, 0, 255), blue])  # the hue runs backwards, like on the keyboard
        opposite = effects.chassis_frames("rainbow", red, blue, offset=0.5)
        self.assertEqual(opposite[0], (0, 255, 255))
        self.assertEqual(effects.chassis_frames("gradient", red, blue, place=1.0), [blue])
        for name in effects.CHASSIS:
            frames = effects.chassis_frames(name, red, blue, offset=0.37, seed=3)
            self.assertTrue(1 <= len(frames) <= effects.CHASSIS_STEPS, name)

    def test_keyboard_right_edge_matches_the_chassis(self):
        pos = {0: (0.5, 0.5), 1: (9.0, 0.5), 2: (17.5, 3.5)}
        for name in ("rainbow", "breathing", "spectrum", "morph"):
            loop = effects.chassis_loop(name, 8)
            frames = effects.chassis_frames(name, (255, 0, 0), (0, 0, 255))
            for j, frame in enumerate(frames):
                t = j * loop / effects.CHASSIS_STEPS
                kb = effects.any_renderer(name)(pos, 18, t, 8, (255, 0, 0), (0, 0, 255))
                self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(kb[2], frame, strict=True)), (name, j))

    def test_long_loops_span_several_packets(self):
        frames = effects.chassis_frames("rainbow", (0, 0, 0), (0, 0, 0))
        fx = {"name": "rainbow", "tempo": 8, "c1": (0, 0, 0), "c2": (0, 0, 0), "frames": frames}
        fx["loop"] = effects.chassis_loop("rainbow", 8)
        acts = protocol.v4_actions(fx)
        # 6 x 800 ms = 4.8 s = the keyboard's period; tempo = duration / 10, like AWCC
        self.assertEqual([a[1:5] for a in acts], [[0x03, 0x20, 0, 80]] * 6)
        out = protocol.elc_zone_effects([(0, fx)])
        self.assertEqual([r[2] for r in out], [0x21, 0x21, 0x23, 0x24, 0x24, 0x21])
        self.assertEqual(out[4][3:11].hex(" "), "02 03 20 00 50 00 ff ff")  # 4th keyframe: cyan
        power = protocol.elc_power((0, 0, 0), fx)
        self.assertEqual(power[4][3:8].hex(" "), "02 00 70 00 0b")  # the button runs ~7x slower: 112 ms, 11
        self.assertEqual(len(power), 2 + 6 * 6)
        one = protocol.v4_actions(
            {"name": "gradient", "tempo": 6, "c1": (0, 0, 0), "c2": (0, 0, 0), "frames": [(1, 2, 3)]}
        )
        self.assertEqual(one, [[0, 7, 0xD0, 0, 0xFA, 1, 2, 3]])

    def test_hostile_state_file_effect_names_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            p.write_text(
                json.dumps(
                    {
                        "keyboard": {
                            "mode": "effect",
                            "effect": {"name": "../../x", "tempo": 5, "c1": [1, 1, 1], "c2": [2, 2, 2]},
                        },
                        "zone_effects": {
                            "lid": {"name": "rm", "tempo": 5, "c2": [0, 0, 0]},
                            "fan": {"name": "pulse", "tempo": 5, "c2": [0, 0, 0]},
                        },
                    }
                ),
                encoding="utf-8",
            )
            s = State(p, IDS, ZONE_IDS)
            self.assertEqual(s.data["keyboard"]["effect"]["name"], "wave")
            self.assertEqual(s.data["zone_effects"]["lid"]["name"], "static")
            self.assertNotIn("fan", s.data["zone_effects"])


class Models(unittest.TestCase):
    ALL = models.load(ROOT / "data/models")

    def test_every_shipped_model_is_valid(self):
        self.assertGreater(len(self.ALL), 20)
        m = self.ALL["alienware-m15-r7"]
        self.assertEqual(m["support"], "verified")
        self.assertEqual({z["id"]: z["index"] for z in m["zones"]}, {"power": 2, "lid": 3, "rear0": 0, "rear1": 1})

    def test_pick_by_dmi_usb_and_choice(self):
        self.assertEqual(models.pick(self.ALL, "Alienware m15 R7")["id"], "alienware-m15-r7")
        self.assertEqual(models.pick(self.ALL, "Dell G15 5520")["keyboard"]["type"], "zones")
        self.assertIsNone(models.pick(self.ALL, "ThinkPad X1"))
        legacy = models.pick(self.ALL, "", usb=["187c:0521"])
        self.assertEqual(legacy["zones"][0]["controller"], "legacy")
        self.assertEqual(models.pick(self.ALL, "Alienware m15 R7", forced="dell-g15-5520")["id"], "dell-g15-5520")
        self.assertEqual(models.pick(self.ALL, "Alienware m15 R7", forced="nope")["id"], "alienware-m15-r7")

    def test_generic_model_from_presence(self):
        g = models.generic({"elc": True, "keyboard": True}, wmi_zones=2)
        models.check(g)
        self.assertEqual(g["keyboard"]["type"], "per-key")
        self.assertEqual([z["id"] for z in g["zones"]], ["elc0", "elc1", "elc2", "elc3", "wmi0", "wmi1"])

    def test_bad_models_are_rejected(self):
        ok = {
            "id": "x",
            "name": "X",
            "support": "reported",
            "keyboard": {"type": "none"},
            "zones": [{"id": "a", "label": "A", "controller": "elc", "index": 0}],
        }
        models.check(ok)
        for bad in (
            {**ok, "support": "sure"},
            {**ok, "zones": [{"id": "a", "label": "A", "controller": "elc", "index": 99}]},
            {**ok, "zones": [{"id": "a", "label": "A", "controller": "legacy", "mask": 0}]},
            {**ok, "zones": [{"id": "a", "label": "A", "controller": "wmi", "index": 0, "role": "power"}]},
            {**ok, "keyboard": {"type": "zones"}},
            {**ok, "usb": ["187c-0521"]},
        ):
            with self.assertRaises(validate.Invalid, msg=repr(bad)):
                models.check(bad)

    def test_zone_effects_follow_the_controller(self):
        self.assertEqual(models.zone_effects({"controller": "elc"})[:3], ("static", "pulse", "morph"))
        self.assertIn("rainbow", models.zone_effects({"controller": "elc"}))
        self.assertEqual(models.zone_effects({"controller": "wmi"}), ("static",))
        with self.assertRaises(validate.Invalid):
            validate.zone_effect("pulse", 5, (1, 2, 3), (4, 5, 6), ("static",))


class Descriptors(unittest.TestCase):
    def test_output_report_sizes(self):
        desc = bytes.fromhex("0600ff0901a1010901150026ff0075089521810209019102c0")
        self.assertEqual(devices.output_reports(desc), {0: 33})
        self.assertEqual(devices.classify("0000187C", desc)[0], "elc")
        self.assertIsNone(devices.classify("0000046D", desc)[0])
        legacy = bytes.fromhex("0600ff0901a10185027508950809019102c0")
        self.assertEqual(devices.classify("0000187C", legacy), ("legacy", {"size": 9}))
        v3 = legacy.replace(bytes.fromhex("9508"), bytes.fromhex("950b"))
        self.assertEqual(devices.classify("0000187C", v3), ("legacy", {"size": 12}))


class LegacyAndWmi(unittest.TestCase):
    def test_legacy_v2_packets(self):
        out = protocol.legacy_colors(9, [(0x2000, (0xF0, 0x80, 0x10)), (0x0001, (1, 2, 3))])
        self.assertEqual(out[0], bytes([0x02, 0x03, 1, 0x00, 0x20, 0x00, 0xF8, 0x10, 0x00]))
        self.assertEqual(out[1], bytes([0x02, 0x04]) + bytes(7))
        self.assertEqual(out[2][:3], bytes([0x02, 0x03, 2]))
        self.assertEqual(out[-1], bytes([0x02, 0x05]) + bytes(7))
        self.assertTrue(all(len(r) == 9 for r in out))

    def test_legacy_v3_packets_are_8_bit(self):
        out = protocol.legacy_colors(12, [(0x10203, (0xAB, 0xCD, 0xEF))])
        self.assertEqual(out[0], bytes([0x02, 0x03, 1, 0x01, 0x02, 0x03, 0xAB, 0xCD, 0xEF, 0, 0, 0]))
        self.assertEqual(protocol.legacy_reset(12), bytes([0x02, 0x07, 0x04]) + bytes(9))

    def test_wmi_value_is_four_bit_per_channel(self):
        self.assertEqual(protocol.wmi_value((255, 128, 0)), "0f0800\n")

    def test_power_index_is_a_parameter(self):
        self.assertIn(
            bytes([0x00, 0x03, 0x23, 0x01, 0x00, 0x01, 0x04]), [r[:7] for r in protocol.elc_power((1, 2, 3), index=4)]
        )


class Packaging(unittest.TestCase):
    def test_version_is_the_same_in_pyproject_and_the_package(self):
        if sys.version_info < (3, 11):
            self.skipTest("tomllib needs Python 3.11")
        else:
            import tomllib

            import alienfix

            pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
            self.assertEqual(pyproject["project"]["version"], alienfix.__version__)


def power_colors(out):
    """{power state: color} from an elc_power sequence."""
    return {r[6]: tuple(out[i + 2][8:11]) for i, r in enumerate(out) if r[1:3] == b"\x03\x22" and r[4] == 0x01}


class PowerButton(unittest.TestCase):
    def test_static_power_color_uses_tempo_1(self):
        sets = [r for r in protocol.elc_power((1, 2, 3)) if r[1:3] == b"\x03\x24"]
        self.assertEqual({r[6:8] for r in sets}, {bytes([0x00, protocol.POWER_STATIC_TEMPO])})

    def test_battery_states_get_their_own_color(self):
        colors = power_colors(protocol.elc_power((1, 2, 3), battery=((9, 8, 7), None)))
        self.assertEqual(
            colors, {s: (9, 8, 7) if s in protocol.BATTERY_STATES else (1, 2, 3) for s in range(0x5B, 0x61)}
        )

    def test_sleep_states_get_their_own_color(self):
        colors = power_colors(protocol.elc_power((1, 2, 3), battery=((9, 8, 7), None), sleep=((0, 0, 0), None)))
        self.assertEqual(
            colors,
            {0x5B: (0, 0, 0), 0x5C: (1, 2, 3), 0x5D: (1, 2, 3), 0x5E: (0, 0, 0), 0x5F: (9, 8, 7), 0x60: (9, 8, 7)},
        )

    def test_power_slowdown_is_per_model_and_tempo_stays_low(self):
        fx = {"name": "morph", "tempo": 5, "c1": (1, 2, 3), "c2": (4, 5, 6), "loop": 4.0}
        for slowdown, ms in ((protocol.POWER_SLOWDOWN, round(2000 / protocol.POWER_SLOWDOWN)), (1, 2000)):
            sets = [r for r in protocol.elc_power((1, 2, 3), fx, slowdown=slowdown) if r[1:3] == b"\x03\x24"]
            self.assertEqual({r[4] << 8 | r[5] for r in sets}, {ms})  # each of the 2 steps: half the loop
            self.assertLessEqual(max(r[7] for r in sets), protocol.POWER_MAX_TEMPO)
        with self.assertRaises(models.Invalid):
            models.check({"id": "x", "name": "X", "support": "reported", "power_slowdown": 0})

    def test_without_battery_zone_all_states_match(self):
        self.assertEqual(power_colors(protocol.elc_power((1, 2, 3))), dict.fromkeys(range(0x5B, 0x61), (1, 2, 3)))

    def test_power_battery_needs_one_power_zone_on_its_index(self):
        base = {"id": "x", "name": "X", "support": "reported"}
        power = {"id": "p", "label": "P", "controller": "elc", "index": 2, "role": "power"}
        battery = {"id": "b", "label": "B", "controller": "elc", "index": 2, "role": "power-battery"}
        sleep = {**battery, "id": "s", "role": "power-sleep"}
        for zones in (
            [battery],
            [power, battery, {**battery, "id": "b2"}],
            [power, {**battery, "index": 3}],
            [sleep],
            [power, sleep, {**sleep, "id": "s2"}],
        ):
            with self.assertRaises(models.Invalid):
                models.check({**base, "zones": zones})
        models.check({**base, "zones": [power, battery, sleep]})


@unittest.skipUnless(importlib.util.find_spec("gi"), "the daemon needs PyGObject")
class ChassisOrder(unittest.TestCase):
    """The power state the button shows goes first, the other zones next, the other
    power states last; the whole sequence first when the power button sets the
    loop clock. Power states that did not change are not sent again."""

    def sent(self, **effects_by_zone):
        from alienfix import daemon

        class Hw:
            def __init__(self):
                self.calls = []

            def presence(self):
                return {"usb": ()}

            def zone_effects(self, items):
                self.calls.append("zones")

            def power(self, *a, **kw):
                self.calls.append(("power", kw.get("states")))

        d = daemon.Daemon.__new__(daemon.Daemon)
        d.hw, d.models, d.model_path, d.fx_epoch = Hw(), models.load(ROOT / "data/models"), Path("/nonexistent"), None
        d.dmi_product = lambda: "Alienware m17 R4"
        d._load_model()
        d.lock = threading.Lock()
        d.on_ac = lambda: True
        with tempfile.TemporaryDirectory() as tmp:
            d.state = State(Path(tmp) / "s.json", [], d.zone_ids)
            for zid, name in effects_by_zone.items():
                d.state.data["zone_effects"][zid]["name"] = name
            d._apply_chassis({"power": True, "zones": True, "fresh": True})
        return d.hw.calls, d

    @staticmethod
    def names(calls):
        return [c if isinstance(c, str) else c[0] for c in calls]

    def test_static_power_button_shows_first_then_zones_then_the_rest(self):
        calls = self.sent()[0]
        self.assertEqual(self.names(calls), ["power", "zones", "power"])
        self.assertEqual(calls[0][1], [0x5C])  # on AC: the state the button shows
        self.assertEqual(calls[2][1], [0x5B, 0x5D, 0x5E, 0x5F, 0x60])

    def test_looping_power_button_goes_first(self):
        calls = self.sent(power="breathing")[0]
        self.assertEqual(self.names(calls), ["power", "zones"])
        self.assertEqual(len(calls[0][1]), 6)  # every state: play restarts the loop

    def test_loop_on_battery_alone_does_not_set_the_clock(self):
        self.assertEqual(self.names(self.sent(**{"power-battery": "breathing"})[0]), ["power", "zones", "power"])

    def test_lights_off_and_on_send_only_changed_states(self):
        d = self.sent()[1]
        d.state.data["zones"]["power-sleep"] = [0, 0, 0]
        d._apply_chassis({"power": True, "fresh": True})
        for enabled in (False, True):
            d.hw.calls.clear()
            d.state.data["enabled"] = enabled
            d._apply_chassis({"power": True, "zones": True})
            self.assertEqual(d.hw.calls[0], ("power", [0x5C]))
            self.assertEqual(d.hw.calls[2], ("power", [0x5D, 0x5F, 0x60]))  # sleep states: black either way
        d.hw.calls.clear()
        d._apply_chassis({"power": True})
        self.assertEqual(d.hw.calls, [])  # nothing changed
        d.on_ac = lambda: False
        d.state.data["zones"]["power-battery"] = [1, 2, 3]
        d._apply_chassis({"power": True})
        self.assertEqual(d.hw.calls[0], ("power", [0x5F]))  # on battery the button shows 0x5F

    def test_keyboard_may_change_once_the_button_shows_the_new_state(self):
        d = self.sent()[1]
        d.power_shown = threading.Event()
        seen = []
        d.hw.power = lambda *a, **kw: seen.append(("power", d.power_shown.is_set()))
        d.hw.zone_effects = lambda items: seen.append(("zones", d.power_shown.is_set()))
        d.state.data["enabled"] = False
        d._apply_chassis({"power": True, "zones": True})
        self.assertEqual(seen, [("power", False), ("zones", True), ("power", True)])

    def test_keyboard_does_not_wait_when_the_power_button_fails(self):
        d = self.sent()[1]
        d.power_shown = threading.Event()

        def broken(*a, **kw):
            raise OSError("controller gone")

        d.hw.power = broken
        d.state.data["enabled"] = False
        with self.assertRaises(OSError):
            d._apply_chassis({"power": True, "zones": True})
        self.assertTrue(d.power_shown.is_set())

    def test_a_failed_power_send_is_sent_again(self):
        d = self.sent()[1]
        d.state.data["zones"]["power-sleep"] = [0, 0, 0]
        d._apply_chassis({"power": True, "fresh": True})
        good = d.hw.power

        def broken(*a, **kw):
            raise OSError("halfway")

        d.hw.power = broken
        d.state.data["enabled"] = False
        with self.assertRaises(OSError):
            d._apply_chassis({"power": True})
        d.hw.power, d.state.data["enabled"] = good, True  # back to the colors held before
        d.hw.calls.clear()
        d._apply_chassis({"power": True})
        self.assertEqual(d.hw.calls[0], ("power", [0x5C]))  # not skipped as unchanged

    def test_power_states_sent_alone_match_the_full_sequence(self):
        full = protocol.elc_power((1, 2, 3), battery=((4, 5, 6), None))
        part = protocol.elc_power((1, 2, 3), battery=((4, 5, 6), None), states=[0x5F, 0x5C])
        blocks = protocol.elc_power_blocks((1, 2, 3), battery=((4, 5, 6), None))
        self.assertEqual(part, [full[0], *blocks[0x5F], *blocks[0x5C], full[-1]])
        self.assertEqual(len(full), 32)

    def test_sleep_zone_reaches_the_power_button(self):
        d = self.sent()[1]
        d.hw.power = lambda *a, **kw: d.hw.calls.append(kw)
        d.state.data["zones"]["power-sleep"] = [0, 0, 0]
        d._apply_chassis({"power": True, "fresh": True})
        self.assertEqual(d.hw.calls[-1]["sleep"][0], (0, 0, 0))

    def test_battery_zone_shares_the_power_button_light(self):
        d = self.sent()[1]
        self.assertEqual(d.elc_lights, [2, 3, 0, 1])


@unittest.skipUnless(importlib.util.find_spec("numpy"), "the light show needs numpy")
class LightShow(unittest.TestCase):
    """alienfix lightshow: styles driven by the same sound as the analyzer."""

    def setUp(self):
        from alienfix import lightshow, spectrum

        self.L, self.S, self.np = lightshow, spectrum, spectrum.np
        keys = {str(i): {"u": i % 20 + 0.5, "v": i // 20 + 0.5} for i in range(120)}
        self.layout = {"keys": keys, "chassis": {"width": 20.0}}
        t = self.np.arange(spectrum.RATE * 3) / spectrum.RATE
        self.kick = 0.8 * self.np.sin(2 * self.np.pi * 55 * t) * self.np.exp(-(t % 0.5) / 0.08)  # 2 a second

    def play(self, draw, sound):
        buf, out = self.np.zeros(self.S.WINDOW), []
        for i in range(0, len(sound) - self.S.HOP, self.S.HOP):
            buf = self.np.concatenate((buf[self.S.HOP :], sound[i : i + self.S.HOP]))
            out.append(draw(buf, self.S.HOP / self.S.RATE))
        return out

    def test_a_kick_drum_is_heard_as_beats(self):
        snd = self.L.Sound(20)
        beats = sum(f["beat"] for f in self.play(snd, self.kick))
        self.assertTrue(5 <= beats <= 7, beats)  # 3 s at 2 a second

    def test_every_style_lights_keys_with_music_and_none_in_silence(self):
        for style in self.L.STYLES:
            with self.subTest(style=style):
                frames = self.play(self.L.drawer(style, self.layout, seed=1), self.kick)
                self.assertEqual(len(frames[-1]), 120)
                self.assertTrue(any(r + g + b > 60 for f in frames for _i, r, g, b in f))
                quiet = self.play(self.L.drawer(style, self.layout, seed=1), self.np.zeros(len(self.kick)))
                self.assertFalse(any(r + g + b > 60 for _i, r, g, b in quiet[-1]))

    def test_command_options(self):
        from alienfix import cli

        self.assertEqual(cli.sound_options([]), (None, None))  # the microphone, the default style
        self.assertEqual(cli.sound_options(["--speakers"]), ("speakers", None))
        self.assertEqual(cli.sound_options(["--source", "x.monitor"]), ("x.monitor", None))
        self.assertEqual(cli.sound_options(["--style", "burst", "--speakers"]), ("speakers", "burst"))

    def test_unknown_style_is_refused(self):
        with self.assertRaises(ValueError):
            self.L.drawer("disco", self.layout)


@unittest.skipUnless(importlib.util.find_spec("numpy"), "the spectrum analyzer needs numpy")
class Spectrum(unittest.TestCase):
    """alienfix spectrum: low notes on the left, bars grow from the row nearest the user."""

    KEYS: ClassVar[dict] = {
        "0": {"u": 0.5, "v": 0.25},  # top left
        "1": {"u": 0.5, "v": 5.25},  # bottom left
        "2": {"u": 19.5, "v": 5.25},  # bottom right
    }

    def setUp(self):
        from alienfix import spectrum

        self.sp = spectrum

    def test_key_bands(self):
        b = self.sp.key_bands(self.KEYS, 20, 20)
        self.assertEqual(b, {0: (0, 1.0), 1: (0, 0.0), 2: (19, 0.0)})

    def test_a_low_tone_is_loudest_on_the_left(self):
        np = self.sp.np
        t = np.arange(self.sp.WINDOW) / self.sp.RATE
        for hz, band in ((66, 0), (7500, 19)):  # bands: 60, 76, 97 ... 8000 Hz
            db = self.sp.band_db(np.sin(2 * np.pi * hz * t), 20)
            self.assertEqual(int(np.argmax(db)), band, hz)

    def test_quiet_room_is_dark_and_no_bass_means_a_dark_left(self):
        np, sp = self.sp.np, self.sp
        rng, dt, t = np.random.default_rng(1), sp.HOP / sp.RATE, np.arange(sp.WINDOW) / sp.RATE
        bars = sp.Bars(20)
        for _ in range(60):  # room noise at about -85 dBFS
            out = bars(0.00005 * rng.standard_normal(sp.WINDOW), dt)
        self.assertEqual(out.max(), 0)
        bars = sp.Bars(20)
        for _ in range(30):  # loud mids, a faint bass line 40 dB below
            out = bars(0.3 * np.sin(2 * np.pi * 1000 * t) + 0.003 * np.sin(2 * np.pi * 66 * t), dt)
        self.assertGreater(out.max(), 0.9)
        self.assertEqual(out[0], 0)  # the bass band stays dark

    def test_bars_light_from_the_bottom_row(self):
        bands = self.sp.key_bands(self.KEYS, 20, 20)
        bars = [0.0] * 20
        bars[0] = 0.5  # half a bar on the left
        f = {i: c for i, *c in self.sp.frame(bands, bars)}
        self.assertEqual(f[1], list(self.sp.GREEN))  # bottom left: lit, green
        self.assertEqual(f[0], [0, 0, 0])  # top left: above the bar
        self.assertEqual(f[2], [0, 0, 0])  # right: silent band
