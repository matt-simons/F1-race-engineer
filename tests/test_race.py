"""Race calls: grid, opening lap, positions, gaps, result.

Shaped on a real F1 23 race at Bahrain: on the grid a second before the
lights, P20 to P8 on lap 1, fastest lap, finished P5.
"""

import struct
import unittest

from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P2, P3

from tests.test_timing import Rig

RACE = 10


def race():
    rig = Rig(session_type=RACE, track_id=3, track_length=5408)
    return rig


def lap(rig, n=1, dist=0.0, pos=20, grid=20, status=4, result=2, ahead_ms=0, last_ms=0,
        others=None):
    pkt = bytearray(S.lap_data(rig.h(P.PACKET_LAP_DATA), n, dist, 0, last_ms, position=pos,
                               driver_status=status, others=others or {}))
    car = list(P.LAP_DATA.unpack_from(pkt, 29))
    car[6], car[22], car[24] = ahead_ms, grid, result
    P.LAP_DATA.pack_into(pkt, 29, *car)
    rig.feed(bytes(pkt))


def event(rig, code, payload=b""):
    rig.feed(S.event(rig.h(P.PACKET_EVENT), code, payload))


def said(rig, key):
    return [c.text for c in rig.calls.queue if c.key == key]


class TestStart(unittest.TestCase):
    def test_radio_check_on_the_grid_before_the_lights(self):
        rig = race()
        lap(rig)
        self.assertEqual(said(rig, "radio_check"), ["Radio check. P20 on the grid. Good luck."])

    def test_no_radio_check_over_the_lights(self):
        rig = race()
        for n in (1, 2, 3):
            event(rig, "STLG", bytes([n]))
        lap(rig)
        self.assertEqual(said(rig, "radio_check"), [])

    def test_quiet_opening_then_one_summary(self):
        rig = race()
        lap(rig)
        event(rig, "LGOT")
        rig.calls.queue.clear()
        for i, pos in enumerate(range(20, 10, -1)):  # P20 -> P11 in the first corners
            rig.t += 2.5
            lap(rig, dist=100.0 + i * 150, pos=pos)
        self.assertEqual(said(rig, "position"), [])
        self.assertTrue(rig.calls.opening)
        rig.calls.say("Wheelspin. Squeeze the throttle.", P3, key="coach_wheelspin")
        self.assertFalse(rig.calls._allowed(rig.calls.queue[-1], rig.t))
        rig.t += 10
        lap(rig, dist=1900.0, pos=11)  # past the end of sector 1 (1800 m)
        self.assertFalse(rig.calls.opening)
        self.assertEqual(said(rig, "position"), ["Great start, up 9. P11."])

    def test_positions_after_the_opening_are_rate_limited(self):
        rig = race()
        lap(rig)
        event(rig, "LGOT")
        rig.t += 31
        lap(rig, dist=1900.0, pos=11)
        rig.calls.queue.clear()
        for _ in range(2):
            rig.t += 2.5
            lap(rig, dist=2500.0, pos=10)
        self.assertEqual(len(said(rig, "position")), 0)  # within 10 s of the summary
        rig.t += 6
        lap(rig, dist=2600.0, pos=10)
        self.assertEqual(len(said(rig, "position")), 1)


class TestLaps(unittest.TestCase):
    def setUp(self):
        self.rig = race()
        lap(self.rig)
        event(self.rig, "LGOT")
        self.rig.t += 31
        lap(self.rig, dist=1900.0, pos=8)
        self.rig.calls.queue.clear()

    def cross(self, n, ms, pos=8, ahead_ms=0):
        # a few samples so the lap has a trace, then the line
        for d in (100.0, 2000.0, 5300.0):
            self.rig.t += 30
            lap(self.rig, n=n, dist=d, pos=pos, ahead_ms=ahead_ms)
            self.rig.feed(S.car_telemetry(self.rig.h(P.PACKET_CAR_TELEMETRY)))
        lap(self.rig, n=n + 1, dist=5.0, pos=pos, last_ms=ms, ahead_ms=ahead_ms)

    def test_lap_one_is_not_a_personal_best_comparison(self):
        self.cross(1, 102074, ahead_ms=900)
        self.assertEqual(said(self.rig, "lap_time"), ["Car ahead 0.9 ahead, DRS range."])
        self.rig.calls.queue.clear()
        self.cross(2, 94972, ahead_ms=1400)
        self.assertEqual(said(self.rig, "lap_time"),
                         ["1 35.0. Car ahead 1.4 ahead, he's pulling away, five tenths a lap."])

    def test_fastest_lap_said_once_with_the_time(self):
        self.cross(1, 102074, ahead_ms=1400)
        self.rig.calls.queue.clear()
        event(self.rig, "FTLP", struct.pack("<Bf", 0, 94.972))
        self.cross(2, 94972, ahead_ms=1400)
        self.assertEqual(said(self.rig, "lap_time"),
                         ["1 35.0. That's the fastest lap of the race. Car ahead 1.4 ahead."])

    def test_gap_trend(self):
        self.cross(1, 102074, ahead_ms=2000)
        self.cross(2, 95500, ahead_ms=1500)
        self.assertTrue(said(self.rig, "lap_time")[-1].endswith(
            "Car ahead 1.5 ahead, you're catching, five tenths a lap."))


class TestStaleCalls(unittest.TestCase):
    def test_lap_call_dropped_if_position_changed_before_it_is_said(self):
        # Real: "Piastri's 0.05 behind, defend" said after Piastri got past.
        rig = race()
        lap(rig)
        event(rig, "LGOT")
        rig.t += 31
        lap(rig, dist=1900.0, pos=3)
        rig.calls.queue.clear()
        for d in (100.0, 2000.0, 5300.0):
            rig.t += 30
            lap(rig, n=1, dist=d, pos=3, ahead_ms=1600)
            rig.feed(S.car_telemetry(rig.h(P.PACKET_CAR_TELEMETRY)))
        lap(rig, n=2, dist=5.0, pos=3, last_ms=76565, ahead_ms=1600)
        call = next(c for c in rig.calls.queue if c.key == "lap_time")
        self.assertTrue(call.valid())
        lap(rig, n=2, dist=50.0, pos=4, ahead_ms=200)  # passed before it was said
        self.assertFalse(call.valid())


class TestResult(unittest.TestCase):
    def test_result_from_the_back(self):
        rig = race()
        lap(rig)
        event(rig, "LGOT")
        rig.t += 31
        lap(rig, dist=1900.0, pos=8)
        rig.history(0, (94813, True))
        rig.history(1, (95342, True))
        lap(rig, n=6, dist=5.0, pos=5, result=3)
        self.assertEqual(said(rig, "result"), [
            "Chequered flag. P5. Up 15 from P20 on the grid. And the fastest lap. "
            "Great job, bring it home."])

    def test_a_win(self):
        rig = race()
        lap(rig, pos=3, grid=3)
        event(rig, "LGOT")
        rig.t += 31
        lap(rig, dist=1900.0, pos=2, grid=3)
        lap(rig, n=6, dist=5.0, pos=1, grid=3, result=3)
        self.assertEqual(said(rig, "result")[0][:19], "That's the win! P1.")


if __name__ == "__main__":
    unittest.main()
