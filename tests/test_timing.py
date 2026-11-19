"""Timing engineer: timesheet, debrief, lost push laps, out-lap prep, traffic.

Numbers are taken from a real F1 23 short-qualifying session at Bahrain.
"""

import unittest

from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P1, P2, CallManager
from f1engineer.engineer import Engineer
from f1engineer.state import SessionState
from f1engineer.voice import SilentPlayer, Voice

from tests.test_engineer import FakeTTS

SHORT_QUALI = 8
NAMES = ("VERSTAPPEN", "SAINZ", "RUSSELL")
# (lap ms, valid, sectors) for the player (car 0) and two rivals
ME = (95041, True, (29604, 42077, 23359))  # sectors as the game rounds them
SAINZ = (94249, True, (30100, 40939, 23210))
RUSSELL = (94364, True, (30142, 41036, 23186))


class Rig:
    """State + call manager + engineer on a controllable clock."""

    def __init__(self, session_type=SHORT_QUALI, track_length=2000, time_left=1080,
                 track_id=99):  # 99: no corner map, so calls don't name corners
        self.t = 100.0
        self.frame = 0
        self.state = SessionState()
        self.calls = CallManager(self.state, Voice(FakeTTS(), radio=False), SilentPlayer(),
                                 clock=lambda: self.t, log=lambda m: None, threaded=False)
        self.eng = Engineer(self.state, self.calls)
        self.eng._radio_check_done = True  # keep the queue to what each test is about
        self.track_length = track_length
        self.session_type = session_type
        self.track_id = track_id
        self.session(time_left)
        self.feed(S.participants(self.h(P.PACKET_PARTICIPANTS), names=NAMES))

    def h(self, pid):
        self.frame += 1
        return S.header(pid, self.t, self.frame)

    def feed(self, pkt):
        self.state.feed(pkt)
        self.eng.update()

    def session(self, time_left):
        self.feed(S.session(self.h(P.PACKET_SESSION), session_type=self.session_type,
                            track_id=self.track_id,
                            track_length=self.track_length, time_left=time_left, duration=1080))

    def history(self, car, *laps):
        self.feed(S.session_history(self.h(P.PACKET_SESSION_HISTORY), car_idx=car, laps=laps))

    def drive(self, lap=1, dist=0.0, current_ms=0, last_ms=0, status=1, sector=0, invalid=0,
              speed=290, throttle=1.0, brake=0.0, steer=0.0, inner=(100, 100, 98, 98),
              others=None):
        self.feed(S.lap_data(self.h(P.PACKET_LAP_DATA), lap, dist, current_ms, last_ms,
                             sector=sector, invalid=invalid, driver_status=status,
                             others=others if others is not None else {}))
        self.feed(S.car_telemetry(self.h(P.PACKET_CAR_TELEMETRY), speed, throttle, steer, brake,
                                  inner=inner))

    def queued(self, key=None):
        return [c.text for c in self.calls.queue if key is None or c.key == key]

    def reference_lap(self, lap_s=40.0):
        """Lap 1 at a steady 50 m/s on a 2 km track, then cross the line."""
        for d in range(0, self.track_length, 20):
            self.t += 20 / 50
            self.drive(lap=1, dist=float(d), current_ms=int(d / 50 * 1000))
        self.t += 0.4
        self.drive(lap=2, dist=0.0, current_ms=0, last_ms=int(lap_s * 1000))


class TestTimesheet(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()
        self.rig.history(0, ME)
        self.rig.history(1, SAINZ)
        self.rig.history(2, RUSSELL)
        self.timing = self.rig.eng.timing

    def test_position_and_gap_on_the_lap_time_call(self):
        self.assertEqual(self.timing.lap_time_suffix(95041, invalid=False),
                         " P3 provisionally, eight tenths off.")
        self.assertEqual(self.timing.lap_time_suffix(94000, invalid=False),
                         " That's P1, two tenths clear.")
        self.assertEqual(self.timing.lap_time_suffix(95041, invalid=True), "")

    def test_debrief_finds_where_the_time_is(self):
        self.assertEqual(
            self.timing.debrief(),
            "P3, eight tenths off Sainz. Fastest sector one of anyone. "
            "Sector two is where it's going, 1.1 seconds off Sainz. Sector three, a tenth off.")

    def test_debrief_when_on_pole(self):
        self.rig.history(0, (94000, True, (29604, 40800, 23596)))
        self.assertEqual(self.timing.debrief(),
                         "P1, two tenths clear. Fastest in sectors one and two.")

    def test_debrief_on_the_in_lap(self):
        self.rig.drive(status=1)
        self.rig.drive(status=2)
        self.assertEqual(len(self.rig.queued("debrief")), 1)

    def test_rival_improving_is_called(self):
        rig = Rig()
        rig.history(0, ME)
        rig.history(1, (96000, True))
        rig.drive(status=3)
        rig.t += 2
        rig.drive(status=3)  # timesheet checked: P1
        rig.history(1, (96000, True), SAINZ)
        rig.t += 2
        rig.drive(status=3)
        self.assertEqual(rig.queued("timesheet"), ["Sainz goes P1. You're P2, eight tenths off."])

    def test_time_trial_has_no_timesheet_calls(self):
        rig = Rig(session_type=13)
        rig.history(0, ME)
        self.assertEqual(rig.eng.timing.lap_time_suffix(95041, invalid=False), "")
        self.assertIsNone(rig.eng.timing.debrief() if rig.eng.timing._timed_session() else None)


class TestPushLaps(unittest.TestCase):
    def test_push_lap_is_silent_until_lost(self):
        rig = Rig()
        rig.reference_lap()
        # Lap 2, on pace at 400 m: still a live push lap, P2 calls wait.
        rig.drive(lap=2, dist=400.0, current_ms=8000)
        rig.calls.say("Ocon improves.", P2, key="timesheet")
        rig.t += 1
        rig.drive(lap=2, dist=420.0, current_ms=8400)
        self.assertIsNone(rig.calls.tick())
        self.assertTrue(rig.calls.on_push_lap())
        # 1.5 s down at 600 m: the lap's gone, the radio opens.
        rig.t += 5
        rig.drive(lap=2, dist=600.0, current_ms=13500)
        self.assertFalse(rig.calls.on_push_lap())
        self.assertEqual(rig.queued("lap_lost"),
                         ["That lap's gone, 1.5 seconds down. Cool the tyres, we'll go again."])
        rig.t += 1
        rig.drive(lap=2, dist=650.0, current_ms=14500)
        self.assertIsNotNone(rig.calls.tick())

    def test_lost_lap_names_the_corner(self):
        # Bahrain, 5408 m: Turn 3 runs 880-1100 m (real mistake was at 916 m).
        rig = Rig(track_id=3, track_length=5408)
        for d in range(0, 5408, 40):
            rig.t += 40 / 57
            rig.drive(lap=1, dist=float(d), current_ms=int(d / 57 * 1000))
        rig.drive(lap=2, dist=0.0, last_ms=95041)
        # Like the real lap: on pace through Turn 1, 0.8 s gone in Turn 2
        # (780-880 m), and the delta only passes a second in Turn 3.
        lost = {d: 0.1 if d < 780 else 0.1 + 0.8 * min(1, (d - 780) / 100) + 0.3 * max(0, (d - 880) / 120)
                for d in range(600, 1000, 20)}
        for d, extra in lost.items():
            rig.drive(lap=2, dist=float(d), current_ms=int((d / 57 + extra) * 1000))
        self.assertEqual(rig.queued("lap_lost"), [
            "That lap's gone, 1.1 seconds down in Turn 2. Cool the tyres, we'll go again."])

    def test_deleted_lap_opens_the_radio(self):
        rig = Rig()
        rig.reference_lap()
        rig.drive(lap=2, dist=300.0, current_ms=6000, invalid=1)
        self.assertFalse(rig.calls.on_push_lap())
        self.assertEqual(rig.queued("invalid"), ["Track limits, that lap's deleted."])

    def test_lap_time_may_play_on_the_straight_after_the_line(self):
        rig = Rig()
        rig.history(1, SAINZ)
        rig.reference_lap()
        calls = [c for c in rig.calls.queue if c.key == "lap_time"]
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].push_ok)
        self.assertTrue(calls[0].text.startswith("Lap time 40.0. That's P1"))
        rig.t += 1
        rig.drive(lap=2, dist=40.0, current_ms=800)
        self.assertIsNone(rig.calls.tick())  # needs a moment on the straight
        rig.t += 0.5
        rig.drive(lap=2, dist=65.0, current_ms=1300)
        self.assertEqual(rig.calls.tick().key, "lap_time")


class TestOutLap(unittest.TestCase):
    def test_tyre_and_traffic_prep_in_the_last_sector(self):
        rig = Rig()
        # Out-lap distances are negative until the line. Car 1, 150 m ahead
        # (3 s at 50 m/s), also on an out-lap.
        rig.drive(dist=-1500.0, status=3, sector=1, inner=(80, 80, 70, 70))
        rig.drive(dist=-600.0, status=3, sector=2, inner=(80, 80, 70, 70),
                  others={1: (1550.0, 3)})
        self.assertEqual(rig.queued("out_lap_prep"), [
            "Tyres still cool, 75 degrees. Work them hard through the last sector. "
            "Fronts are the cold ones. Car ahead 3 seconds, on an out-lap. "
            "Back off, make a gap before the line."])
        rig.drive(dist=-500.0, status=3, sector=2)
        self.assertEqual(len(rig.queued("out_lap_prep")), 1)  # once per out-lap

    def test_warm_tyres_clear_track(self):
        rig = Rig()
        rig.drive(dist=-600.0, status=3, sector=2, inner=(94, 94, 92, 92))
        self.assertEqual(rig.queued("out_lap_prep"),
                         ["Tyres are in the window. Clear track ahead."])

    def test_car_behind_on_a_push_lap(self):
        rig = Rig()
        rig.drive(dist=1000.0, status=3, others={2: (920.0, 1)})
        texts = [c.text for c in rig.calls.queue if c.priority == P1]
        self.assertEqual(texts, ["Car behind on a push lap, 2 seconds. Let it through."])
        rig.drive(dist=1010.0, status=3, others={2: (950.0, 1)})
        self.assertEqual(len([c for c in rig.calls.queue if c.priority == P1]), 1)


class TestSessionTime(unittest.TestCase):
    def test_runs_left_when_back_in_the_garage(self):
        rig = Rig(time_left=751)
        rig.reference_lap(lap_s=95.0)
        rig.drive(lap=2, status=2)
        rig.drive(lap=2, status=0, speed=0)
        self.assertEqual(rig.queued("garage"), ["12 minutes left. Time for 2 more runs."])

    def test_time_markers(self):
        rig = Rig(time_left=301)
        rig.drive(status=4)
        rig.session(299)
        rig.drive(status=4)
        self.assertEqual(rig.queued("time_left"), ["5 minutes left in the session."])

    def test_radio_check_says_time_left(self):
        rig = Rig()
        rig.eng._radio_check_done = False
        rig.feed(S.car_status(rig.h(P.PACKET_CAR_STATUS)))
        rig.drive(status=3, speed=80)
        rig.t += 6
        rig.drive(status=3, speed=80)
        self.assertEqual(len(rig.queued("radio_check")), 1)
        self.assertIn("qualifying. 18 minutes left. Traction", rig.queued("radio_check")[0])

    def test_chequered_flag_on_a_push_lap(self):
        rig = Rig(time_left=5)
        rig.drive(status=1)
        rig.session(0)
        rig.drive(status=1)
        calls = [c for c in rig.calls.queue if c.key == "flag"]
        self.assertEqual([c.text for c in calls],
                         ["Chequered flag's out. This is the last lap, make it count."])
        self.assertTrue(calls[0].push_ok)


class TestMistakes(unittest.TestCase):
    """From a real session: spun on the first push lap, then a PB, then lifted
    to cool the tyres."""

    def slide(self, rig, angle_deg, speed_ms, dist, lap=1, others=None):
        import math
        a = math.radians(angle_deg)
        rig.feed(S.motion_ex(rig.h(P.PACKET_MOTION_EX),
                             local_velocity=(speed_ms * math.sin(a), 0.0, speed_ms * math.cos(a))))
        rig.drive(lap=lap, dist=dist, speed=int(speed_ms * 3.6), throttle=0.0,
                  others=others if others is not None else {})

    def test_spin_on_first_push_lap(self):
        rig = Rig()
        rig.drive(lap=1, dist=1000.0, current_ms=20000)
        self.slide(rig, 10, 47, 1010.0)            # normal cornering
        self.assertTrue(rig.calls.on_push_lap())
        self.slide(rig, 120, 40, 1020.0)           # spinning
        self.assertFalse(rig.calls.on_push_lap())  # lap's gone, radio opens
        self.assertEqual(rig.queued("spin"), [])   # don't talk mid-spin
        self.slide(rig, 179, 10, 1025.0)
        rig.feed(S.motion_ex(rig.h(P.PACKET_MOTION_EX)))  # stopped
        rig.drive(lap=1, dist=1025.0, speed=0, throttle=0.0)
        self.assertEqual(rig.queued("spin"), ["You OK? That lap's gone. Careful rejoining."])
        # A car arriving while you rejoin
        rig.t += 2
        rig.drive(lap=1, dist=1025.0, speed=20, others={1: (950.0, 1)})
        self.assertEqual(rig.queued("rejoin"), ["Car coming, 2 seconds. Stay off the racing line."])

    def test_spin_lap_is_no_reference(self):
        rig = Rig()
        rig.calls.lost_laps.add(1)  # spun on lap 1
        rig.reference_lap(lap_s=106.7)
        self.assertIsNone(rig.eng.timing.delta.reference())
        lap_calls = rig.queued("lap_time")
        self.assertEqual(lap_calls, ["Lap time 1 46.7."])

    def test_no_personal_best_against_a_spin_lap(self):
        rig = Rig()
        rig.calls.lost_laps.add(1)
        rig.reference_lap(lap_s=106.7)
        rig.calls.cancel("lap_time")
        for d in range(0, 2000, 50):
            rig.t += 1
            rig.drive(lap=2, dist=float(d), current_ms=int(d / 50 * 1000))
        rig.drive(lap=3, dist=0.0, last_ms=94527)
        self.assertEqual(rig.queued("lap_time"), ["Lap time 1 34.5."])

    def test_lifting_to_cool_the_tyres_is_silent(self):
        rig = Rig()
        rig.reference_lap()
        rig.drive(lap=2, dist=100.0, current_ms=2000)
        rig.drive(lap=2, dist=150.0, current_ms=3000, throttle=0.0, speed=280)
        rig.t += 1.2
        rig.drive(lap=2, dist=200.0, current_ms=4500, throttle=0.0, speed=270)
        self.assertFalse(rig.calls.on_push_lap())
        self.assertEqual(rig.queued("lap_lost"), [])

    def test_first_push_lap_lost_against_leader_sectors(self):
        rig = Rig()
        rig.history(1, SAINZ)
        rig.feed(S.lap_data(rig.h(P.PACKET_LAP_DATA), 1, 900.0, 34000, 0, sector=1, s1=34000,
                            driver_status=1, others={}))
        self.assertEqual(rig.queued("lap_lost"),
                         ["That lap's gone, 3.9 seconds down. Cool the tyres, we'll go again."])

    def test_first_push_lap_on_pace_is_not_lost(self):
        rig = Rig()
        rig.history(1, SAINZ)
        rig.feed(S.lap_data(rig.h(P.PACKET_LAP_DATA), 1, 900.0, 30500, 0, sector=1, s1=30500,
                            driver_status=1, others={}))
        self.assertTrue(rig.calls.on_push_lap())

    def test_stale_timesheet_call_dropped_when_you_improve(self):
        rig = Rig()
        rig.history(0, (106683, True))
        rig.history(1, (96000, True))
        rig.history(2, (110000, True))
        rig.drive(status=1)
        rig.t += 2
        rig.drive(status=1)
        rig.history(2, (110000, True), RUSSELL)  # passes you
        rig.t += 2
        rig.drive(status=1)
        self.assertEqual(len(rig.queued("timesheet")), 1)  # held: you're on a push lap
        rig.history(0, (106683, True), (94000, True))      # ...and then you go P1
        rig.t += 2
        rig.drive(status=1)
        self.assertEqual(rig.queued("timesheet"), [])

    def test_track_limits_warnings_are_counted(self):
        import struct
        rig = Rig()
        for _ in range(2):
            rig.feed(S.event(rig.h(P.PACKET_EVENT), "PENA",
                             struct.pack("<7B", 5, 27, 0, 255, 255, 1, 0)))
        self.assertEqual(rig.queued("penalty"), ["That's your second track limits warning."])


class TestCutOff(unittest.TestCase):
    def test_cut_off_call_comes_back(self):
        rig = Rig(session_type=1)
        rig.drive(status=2)
        rig.calls.tick()
        rig.calls.say("P4, four tenths off Hamilton. Sector two is where it's going.", P2,
                      key="debrief")
        rig.t += 1
        self.assertEqual(rig.calls.tick().key, "debrief")
        rig.calls.say("Car behind on a push lap, 2 seconds. Let it through.", P1, key="behind")
        rig.t += 0.5
        self.assertEqual(rig.calls.tick().key, "behind")
        self.assertEqual(rig.queued("debrief"),
                         ["P4, four tenths off Hamilton. Sector two is where it's going."])

    def test_garage_call_covers_the_time_marker(self):
        rig = Rig(time_left=631)
        rig.drive(status=2)
        rig.drive(status=0, speed=0)
        self.assertEqual(len(rig.queued("garage")), 1)
        rig.session(599)
        rig.drive(status=0, speed=0)
        self.assertEqual(rig.queued("time_left"), [])


if __name__ == "__main__":
    unittest.main()
