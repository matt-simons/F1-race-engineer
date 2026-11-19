"""Lap comparison (milestone 4), on Bahrain's corner map (track 3)."""

import unittest

from f1engineer import lapcompare as LC
from f1engineer.corners import _maps
from f1engineer.rules import Incident
from f1engineer.state import LapTrace, TraceSample

BAHRAIN = 3
TRACK_M = 5408
T9 = (2525, 2685)
T10 = (2685, 2800)
T14_15 = (4765, 5080)


def lap(num, changes=None):
    """A synthetic lap: 80 m/s on straights, 25 m/s at each corner's middle,
    braking from 120 m before a corner. `changes` per corner start_m:
    {"brake_shift": metres later, "apex": m/s, "throttle_shift": metres later}.
    Turn 9 is taken flat, as at the real Bahrain."""
    changes = {T9[0]: {"flat": True}, **(changes or {})}
    corners = [s for s in _maps()[BAHRAIN]["segments"] if s["type"] != "straight"]
    t, samples = 0.0, []
    for d in range(0, TRACK_M, 5):
        speed, brake, throttle = 80.0, 0.0, 1.0
        for c in corners:
            ch = changes.get(c["start_m"], {})
            if ch.get("flat"):
                continue
            bstart = c["start_m"] - 120 + ch.get("brake_shift", 0)
            mid = (c["start_m"] + c["end_m"]) / 2
            apex = ch.get("apex", 25.0)
            full = mid + 60 + ch.get("throttle_shift", 0)
            if bstart <= d < mid:
                f = (d - bstart) / max(1, mid - bstart)
                speed, brake, throttle = 80 - (80 - apex) * f, 1.0, 0.0
            elif mid <= d < full:
                f = (d - mid) / max(1, full - mid)
                speed, throttle = apex + (80 - apex) * f, 0.6
        samples.append(TraceSample(t, float(d), int(speed * 3.6), throttle, brake, 0.0, 5, 10000,
                                   (700,) * 4, (90,) * 4, (100,) * 4, None, None, None, None, None))
        t += 5 / speed
    tr = LapTrace(num, samples)
    tr.lap_time_ms = int(t * 1000)
    return tr


class TestCompare(unittest.TestCase):
    def test_late_braking_and_lock_up_at_turn_10(self):
        ref = lap(3)
        cur = lap(4, {T10[0]: {"brake_shift": 15, "apex": 18.0}})
        inc = [Incident("lockup", 4, 0, 2650, "Turn 10", {2, 3}, -0.9, 0.4)]
        segs = LC.compare(cur, ref, BAHRAIN, inc)
        worst = max((d for d in segs if d.kind == "corner"), key=lambda d: d.time_s)
        self.assertEqual(worst.name, "Turn 10")
        self.assertEqual(worst.causes[:2], ["braked 15 m later", "locked up"])
        self.assertTrue(worst.causes[2].endswith("km/h slower at the apex"), worst.causes)
        line = LC.spoken(LC.coaching_line(segs, new_best=False))
        self.assertTrue(line.startswith("Turn 10 cost you"), line)
        self.assertIn("Braked 15 metres later, locked up.", line)
        self.assertTrue(line.endswith("Back to your old brake marker."))

    def test_new_best_says_where_it_came_from(self):
        ref = lap(2)
        cur = lap(3, {T14_15[0]: {"apex": 31.0}})
        segs = LC.compare(cur, ref, BAHRAIN)
        line = LC.spoken(LC.coaching_line(segs, new_best=True))
        self.assertTrue(line.startswith("Most of it from Turns 14 and 15"), line)
        self.assertIn("kilometres an hour quicker at the apex", line)

    def test_identical_laps_say_nothing(self):
        segs = LC.compare(lap(4), lap(3), BAHRAIN)
        self.assertIsNone(LC.coaching_line(segs, new_best=False))

    def test_unknown_track_is_empty(self):
        self.assertEqual(LC.compare(lap(4), lap(3), 99), [])

    def test_brief_release_mid_corner_is_one_braking_run(self):
        # Real lap 3: brake on at 2628 m, off for ~5 m at 2711 m, on again.
        ref = lap(3)
        for x in ref.samples:
            if 2709 <= x.lap_distance <= 2714:
                x.brake = 0.0
        t10 = next(d for d in LC.compare(lap(4), ref, BAHRAIN) if d.name == "Turn 10")
        self.assertEqual(t10.brake_m, 0)

    def test_late_throttle(self):
        segs = LC.compare(lap(4, {T10[0]: {"throttle_shift": 40}}), lap(3), BAHRAIN)
        t10 = next(d for d in segs if d.name == "Turn 10")
        self.assertIn("full throttle 40 m later", t10.causes)


class TestTheoreticalBest(unittest.TestCase):
    def test_free_time_from_another_lap(self):
        # Like the real race: the best lap (3) was slow through 14-15, lap 2 wasn't.
        laps = {2: lap(2, {T14_15[0]: {"apex": 31.0}, T10[0]: {"apex": 15.0}}),
                3: lap(3)}
        self.assertLess(laps[3].lap_time_ms, laps[2].lap_time_ms)  # 3 is the best lap
        tb = LC.best_segments(laps, BAHRAIN, skip=set())
        self.assertEqual(tb["best_lap"], 3)
        self.assertEqual(tb["free_time"][0]["where"], "Turns 14 and 15")
        self.assertEqual(tb["free_time"][0]["lap"], 2)
        self.assertLess(tb["theoretical_best_ms"], laps[3].lap_time_ms)


class TestSpoken(unittest.TestCase):
    def test_units(self):
        self.assertEqual(LC.spoken("braked 13 m later, 10 km/h slower, 0.14 s lost"),
                         "braked 13 metres later, 10 kilometres an hour slower, "
                         "0.14 seconds lost")


if __name__ == "__main__":
    unittest.main()
