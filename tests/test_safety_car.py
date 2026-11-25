"""Behind the safety car, pit stops, flashbacks, penalties: shaped on a real
F1 23 race at Las Vegas with two safety cars. Passed Magnussen under the
safety car and was told "Nice move on Magnussen"; ran into him under the
first one with no warning; "Lost one to Stroll" while sat in the pit box."""

import unittest

from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P0, P1, P2, Call

from tests.test_race import event, lap, race, said

ME, SAI, RUS = 0, 1, 2  # the player is car 0


def racing(pos=18):
    """A race past the opening lap, P`pos`."""
    rig = race()
    lap(rig)
    event(rig, "LGOT")
    rig.t += 31
    lap(rig, dist=1900.0, pos=pos)
    rig.calls.queue.clear()
    return rig


def field(rig, me_pos, others, me_dist=2000.0, me_speed=150, me_pit=0):
    """Set every car's position (and the player's) directly in the state.
    others: idx -> (position, lap distance, speed, pit status)."""
    s = rig.state
    for i, c in enumerate(s.all_laps):
        c["result_status"] = 2 if i <= 2 else 0
    me = s.all_laps[ME]
    me.update(car_position=me_pos, lap_distance=me_dist, pit_status=me_pit)
    s.lap = me
    tel = [dict(s.telemetry or {}, speed_kph=0, brake=0.0) for _ in range(len(s.all_laps))]
    tel[ME].update(speed_kph=me_speed, brake=0.0)
    for idx, (pos, dist, speed, pit) in others.items():
        s.all_laps[idx].update(car_position=pos, lap_distance=dist, pit_status=pit)
        tel[idx]["speed_kph"] = speed
    s.all_telemetry = tel
    s.telemetry = tel[ME]


def tick(rig, dt=0.5, n=1):
    for _ in range(n):
        rig.t += dt
        rig.eng.race.update()


class TestSafetyCarPasses(unittest.TestCase):
    def setUp(self):
        self.rig = racing()
        self.rig.feed(S.car_telemetry(self.rig.h(P.PACKET_CAR_TELEMETRY)))
        self.rig.eng._safety_car_change(0, 1)
        self.rig.calls.queue.clear()
        field(self.rig, 18, {SAI: (17, 2030.0, 120, 0)})
        tick(self.rig)

    def test_pass_on_track_must_be_given_back(self):
        field(self.rig, 17, {SAI: (18, 1990.0, 90, 0)})
        tick(self.rig, n=3)
        calls = [c for c in self.rig.calls.queue if c.key == "sc_pass"]
        self.assertEqual([(c.text, c.priority) for c in calls],
                         [("Safety car! Give the place back to Sainz.", P0)])
        self.assertEqual(said(self.rig, "position"), [])  # never "Nice move on Sainz"
        self.assertTrue(calls[0].valid())
        field(self.rig, 18, {SAI: (17, 2010.0, 90, 0)})  # given back
        self.assertFalse(calls[0].valid())

    def test_passing_a_car_that_pits_is_fine(self):
        field(self.rig, 17, {SAI: (18, 1990.0, 60, 1)})
        tick(self.rig, n=3)
        self.assertEqual(said(self.rig, "sc_pass"), [])

    def test_passing_a_stopped_car_is_fine(self):
        # Real: Sargeant at 53 km/h, retired five seconds later.
        field(self.rig, 17, {SAI: (18, 1990.0, 53, 0)})
        tick(self.rig, n=3)
        self.assertEqual(said(self.rig, "sc_pass"), [])

    def test_closing_fast_on_the_queue(self):
        # Real: 320 km/h behind the safety car, the queue braked, hit Magnussen.
        field(self.rig, 18, {SAI: (17, 2040.0, 200, 0)}, me_speed=260)
        tick(self.rig)
        self.assertEqual(said(self.rig, "sc_close"),
                         ["Easy, you're closing fast on Sainz. Leave a gap, the queue bunches up."])
        self.rig.calls.queue.clear()
        tick(self.rig)
        self.assertEqual(said(self.rig, "sc_close"), [])  # not again straight away

    def test_restart_says_where_you_are(self):
        self.rig.eng._safety_car_change(1, 0)
        self.assertEqual(said(self.rig, "position"), ["P18 for the restart, Sainz ahead."])
        self.assertEqual(said(self.rig, "sc"), ["Green flag, green flag. Back to racing."])


class TestSafetyCarLaps(unittest.TestCase):
    def test_no_lap_call_or_coaching_behind_the_safety_car(self):
        rig = racing(pos=8)
        rig.state.session["safety_car_status"] = 1  # as the next session packet would say
        rig.eng.update()
        self.assertEqual(said(rig, "sc"), ["Safety car, safety car. No overtaking."])
        rig.calls.queue.clear()
        for d in (100.0, 2000.0, 5300.0):
            rig.t += 30
            lap(rig, n=2, dist=d, pos=8, ahead_ms=1600)
            rig.feed(S.car_telemetry(rig.h(P.PACKET_CAR_TELEMETRY)))
        lap(rig, n=3, dist=5.0, pos=8, last_ms=126448, ahead_ms=1600)
        self.assertEqual(said(rig, "lap_time"), [])
        self.assertIn(2, rig.calls.dirty_laps)


class TestPitStop(unittest.TestCase):
    def test_one_call_for_the_stop(self):
        rig = racing(pos=9)
        rig.feed(S.car_telemetry(rig.h(P.PACKET_CAR_TELEMETRY)))
        field(rig, 9, {SAI: (8, 2100.0, 200, 0), RUS: (10, 1900.0, 200, 0)})
        tick(rig)
        for pos in (10, 11, 12):  # cars going by while you're in the box
            field(rig, pos, {SAI: (pos - 1, 2100.0, 200, 0)}, me_pit=2, me_speed=0)
            tick(rig, dt=3)
        self.assertEqual(said(rig, "position"), [])
        field(rig, 12, {SAI: (11, 2100.0, 200, 0)}, me_pit=0, me_speed=80)
        tick(rig)
        self.assertEqual(said(rig, "position"), ["Out in P12, Sainz ahead."])


class TestCallPriority(unittest.TestCase):
    def test_flag_jumps_the_urgent_queue(self):
        rig = racing()
        q = rig.calls
        for text in ("We've lost the front wing. Box this lap, new nose.",
                     "Car coming, 1 second. Stay off the racing line."):
            q.say(text, P1)
        q.say("Safety car, safety car. No overtaking.", P0, key="sc")
        self.assertEqual(q.tick().text, "Safety car, safety car. No overtaking.")

    def test_flag_cuts_off_an_urgent_call(self):
        rig = racing()
        q = rig.calls
        q.say("You OK? Careful rejoining.", P1, key="spin")
        q.tick()
        q.say("Safety car, safety car. No overtaking.", P0, key="sc")
        self.assertEqual(q.tick().text, "Safety car, safety car. No overtaking.")

    def test_muted_after_the_session_ends(self):
        rig = racing()
        event(rig, "SEND")
        self.assertIsNone(rig.calls.say("11 minutes left. Time for 2 more runs.", P2))
        self.assertIsNotNone(rig.calls.say("Chequered flag. P4.", P1, key="result"))

    def test_flashback_clears_the_queue(self):
        rig = racing()
        rig.calls.say("Stop-go penalty, for the collision with Sainz.", P1, key="penalty")
        event(rig, "FLBK", b"\x00" * 8)
        self.assertEqual(rig.calls.queue, [])
        self.assertIn(rig.state.lap["current_lap_num"], rig.calls.dirty_laps)


class TestPenalties(unittest.TestCase):
    def text(self, ptype, inf, other=255, time_s=255):
        rig = racing()
        return rig.eng.penalty_text({"penalty_type": ptype, "infringement_type": inf,
                                     "other_vehicle_idx": other, "time_s": time_s})

    def test_stop_go_for_a_collision(self):
        self.assertEqual(self.text(1, 3, other=SAI),
                         "Stop-go penalty, for the collision with Sainz. Box to serve it.")

    def test_time_penalty_for_warnings(self):
        self.assertEqual(self.text(4, 21, time_s=3), "3 second penalty, for too many warnings.")

    def test_warning_for_contact(self):
        self.assertEqual(self.text(5, 4, other=RUS), "That's a warning, for contact with Russell.")

    def test_track_limits_warning_counts(self):
        self.assertEqual(self.text(5, 7), "That's your first track limits warning.")


if __name__ == "__main__":
    unittest.main()
