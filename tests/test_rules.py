"""Rules engine: lock-ups, wheelspin, spin causes, temps, race checks.

Uses Bahrain's corner map (track 3): Turn 1 is 540-780 m, Turn 8 2125-2375 m,
Turn 11 3290-3585 m. Slip numbers are from real F1 23 sessions.
"""

import math
import unittest

from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P2, P3

from tests.test_timing import Rig

PRACTICE, SHORT_QUALI, RACE, TIME_TRIAL = 1, 8, 10, 13
DT = 1 / 60


def bahrain(session_type=PRACTICE, **kw):
    rig = Rig(session_type=session_type, track_id=3, track_length=5408, **kw)
    rig.eng._radio_check_done = True
    return rig


def frame(rig, dist, speed=250, brake=0.0, throttle=1.0, slip=(0.0,) * 4, body_deg=0.0,
          gear=7, status=4, inner=(100, 100, 98, 98), brakes=(700,) * 4, lap=1):
    rig.t += DT
    rig.frame += 1
    h = lambda pid: S.header(pid, rig.t, rig.frame)
    v = speed / 3.6
    a = math.radians(body_deg)
    rig.state.feed(S.lap_data(h(P.PACKET_LAP_DATA), lap, dist, 0, 0, driver_status=status,
                              others={}))
    rig.state.feed(S.motion_ex(h(P.PACKET_MOTION_EX), slip=slip,
                               local_velocity=(v * math.sin(a), 0.0, v * math.cos(a))))
    rig.state.feed(S.car_telemetry(h(P.PACKET_CAR_TELEMETRY), speed, throttle, 0.0, brake,
                                   gear=gear, inner=inner, brakes=brakes))
    rig.eng.update()


def brake_zone(rig, start, slip_fl=0.0, slip_fr=0.0, frames=12, speed=200):
    """Hard braking from `start` m, front slips held for `frames` samples."""
    for i in range(30):
        s = (0.0, 0.0, slip_fl, slip_fr) if i < frames else (-0.03,) * 4
        frame(rig, start + i * 3, speed=speed, brake=1.0, throttle=0.0, slip=s)
    for i in range(40):  # back on the power: lets the incident close
        frame(rig, start + 90 + i * 3, speed=150)


def coaching(rig):
    return [(c.text, c.priority) for c in rig.calls.queue if c.key.startswith("coach_")]


class TestLockups(unittest.TestCase):
    def test_one_small_lock_up_is_kept_not_said(self):
        rig = bahrain()
        brake_zone(rig, 450, slip_fl=-0.45)
        self.assertEqual(coaching(rig), [])
        self.assertEqual([(i.kind, i.corner) for i in rig.eng.rules.incidents],
                         [("lockup", "Turn 1")])

    def test_abs_blips_are_ignored(self):
        rig = bahrain()
        brake_zone(rig, 450, slip_fl=-0.25, frames=20)  # shallow, however long
        brake_zone(rig, 1300, slip_fr=-0.45, frames=3)  # deeper, but only 50 ms
        self.assertEqual(coaching(rig), [])

    def test_short_sharp_lock_up(self):
        rig = bahrain()
        brake_zone(rig, 450, slip_fl=-0.65, frames=5)  # real: -0.65 for ~0.07 s
        self.assertEqual(len(rig.eng.rules.incidents), 1)

    def test_same_wheel_again_and_again_is_a_pattern_with_advice(self):
        # Real Montreal race: front right 6 times in 4 corners, bias 63% front, ABS off.
        rig = bahrain(session_type=RACE)
        st = bytearray(S.car_status(rig.h(P.PACKET_CAR_STATUS), abs_on=0))
        car = list(P.CAR_STATUS.unpack_from(st, 29))
        car[3] = 63
        P.CAR_STATUS.pack_into(st, 29, *car)
        rig.feed(bytes(st))
        for start in (450, 1300, 2690):  # into Turns 1, 4 and 10
            brake_zone(rig, start, slip_fr=-0.45)
        said = [c.text for c in rig.calls.queue if c.key == "lock_pattern"]
        self.assertEqual(said, ["Front right's locked 3 times now, Turn 1, Turn 4 and Turn 10. "
                                "Bias is 63, try a couple of clicks back. "
                                "And ease the first squeeze on the brake."])

    def test_big_lock_up_and_a_repeat(self):
        rig = bahrain()
        brake_zone(rig, 450, slip_fl=-0.9, slip_fr=-0.9, frames=30)
        self.assertEqual(coaching(rig), [("Big lock-up, both fronts, into Turn 1.", P3)])
        rig.calls.cancel("coach_lockup")
        brake_zone(rig, 450, slip_fl=-0.4)
        self.assertEqual(coaching(rig), [
            ("Locked the front left into Turn 1. That's twice at Turn 1. "
             "Ease the first squeeze on the brake.", P3)])

    def test_slow_speed_is_ignored(self):
        rig = bahrain()
        brake_zone(rig, 450, slip_fl=-0.9, frames=20, speed=40)
        self.assertEqual(coaching(rig), [])


class TestWheelspin(unittest.TestCase):
    def spin_out(self, rig, slip=0.3, frames=15, gear=2, body_deg=0.0):
        for i in range(50):
            s = (slip, slip, 0.0, 0.0) if i < frames else (0.02,) * 4
            frame(rig, 2380 + i * 2, speed=90 + i, slip=s, gear=gear,
                  body_deg=body_deg if i < frames else 0.0)

    def test_wheelspin_out_of_turn_8(self):
        rig = bahrain()
        self.spin_out(rig)
        self.assertEqual(coaching(rig), [("Wheelspin out of Turn 8. Squeeze the throttle.", P3)])

    def test_repeat_in_low_gear_says_short_shift(self):
        rig = bahrain()
        self.spin_out(rig)
        rig.calls.cancel("coach_wheelspin")
        self.spin_out(rig)
        self.assertEqual(coaching(rig), [
            ("Wheelspin out of Turn 8. Keeps stepping out at Turn 8. Short-shift.", P3)])

    def test_sideways_is_part_of_a_spin_not_coaching(self):
        rig = bahrain()
        self.spin_out(rig, body_deg=45)
        self.assertEqual(coaching(rig), [])
        self.assertTrue(rig.eng.rules.incidents[0].sideways)


class TestSpinCause(unittest.TestCase):
    def test_lost_the_rear_out_of_turn_11(self):
        # Like the real one: wheelspin at 174 km/h in 5th out of Turn 11, then round.
        rig = bahrain(session_type=SHORT_QUALI)
        for i in range(10):
            frame(rig, 3560 + i * 4, speed=174, slip=(0.45, 0.37, 0, 0), gear=5, status=1,
                  body_deg=5 + i * 3)
        for i, ang in enumerate((70, 120, 179, 179, 150)):
            frame(rig, 3600 + i, speed=100 - i * 15, slip=(0.5, 0.5, -0.5, -0.5),
                  throttle=0.0, body_deg=ang, status=1)
        rig.feed(S.motion_ex(rig.h(P.PACKET_MOTION_EX)))  # stopped
        frame(rig, 3605, speed=0, throttle=0.0, status=1)
        spin = [c.text for c in rig.calls.queue if c.key == "spin"]
        self.assertEqual(spin, ["You OK? Lost the rear on the throttle out of Turn 11. "
                                "That lap's gone. Careful rejoining."])
        self.assertEqual(coaching(rig), [])


class TestQualifying(unittest.TestCase):
    def test_no_coaching_but_the_debrief_has_it(self):
        rig = bahrain(session_type=SHORT_QUALI)
        rig.history(0, (95041, True, (29604, 42077, 23359)))
        rig.history(1, (94249, True, (30100, 40939, 23210)))
        frame(rig, -300, status=3)              # out-lap
        frame(rig, 100, status=1)               # push lap
        brake_zone(rig, 450, slip_fl=-0.45)
        for i in range(50):
            frame(rig, 2380 + i * 2, speed=90 + i, slip=(0.3, 0.3, 0, 0) if i < 15 else (0,) * 4,
                  gear=2, status=1)
        rig.calls.tick()
        self.assertEqual(coaching(rig), [])      # P3 never plays in qualifying...
        rig.calls.queue.clear()
        frame(rig, 5000, status=2)              # ...in-lap: debrief
        debrief = [c.text for c in rig.calls.queue if c.key == "debrief"]
        self.assertEqual(len(debrief), 1)
        self.assertTrue(debrief[0].endswith("Lock-up into Turn 1. Wheelspin out of Turn 8."),
                        debrief[0])

    def test_summary_lists_corners(self):
        from f1engineer.rules import Incident, RulesEngine
        inc = [Incident("lockup", 1, 0, 0, "Turn 1"), Incident("lockup", 1, 1, 0, "Turn 10"),
               Incident("lockup", 1, 2, 0, "Turn 1"), Incident("wheelspin", 1, 3, 0, "Turn 8")]
        self.assertEqual(RulesEngine.summary(inc),
                         "Lock-ups into Turns 1 and 10. Wheelspin out of Turn 8.")


class TestTemps(unittest.TestCase):
    def drive_for(self, rig, seconds, **kw):
        for i in range(int(seconds * 60)):
            frame(rig, 3000 + i % 300, **kw)

    def test_rears_overheating(self):
        rig = bahrain(session_type=RACE)
        self.drive_for(rig, 11, inner=(115, 114, 100, 100))
        self.assertEqual([c.text for c in rig.calls.queue if c.key == "tyre_temp"], [
            "Rears overheating, 114 degrees. Manage the traction out of the slow corners."])

    def test_normal_push_lap_temps_are_quiet(self):
        rig = bahrain(session_type=RACE)
        self.drive_for(rig, 15, inner=(108, 107, 98, 99))  # real push-lap range: 98-108
        self.assertEqual([c for c in rig.calls.queue if c.key == "tyre_temp"], [])

    def test_time_trial_has_no_temps(self):
        rig = bahrain(session_type=TIME_TRIAL)
        self.drive_for(rig, 11, inner=(130, 130, 130, 130))
        self.assertEqual([c for c in rig.calls.queue if c.key == "tyre_temp"], [])

    def test_cold_brakes_behind_the_safety_car(self):
        rig = bahrain(session_type=RACE)
        pkt = bytearray(S.session(rig.h(P.PACKET_SESSION), track_id=3, session_type=RACE,
                                  track_length=5408))
        pkt[29 + 19 + 105] = 1  # safety car out
        rig.feed(bytes(pkt))
        self.drive_for(rig, 11, speed=150, brakes=(280, 280, 300, 300))
        self.assertEqual([c.text for c in rig.calls.queue if c.key == "brakes_cold"],
                         ["Brakes are cold, 300 degrees. Keep some heat in them."])


class TestRace(unittest.TestCase):
    def test_wear_milestone_with_rate(self):
        rig = bahrain(session_type=RACE)
        frame(rig, 100)
        rig.feed(S.car_damage(rig.h(P.PACKET_CAR_DAMAGE), wear=(36.0, 37.0, 38.0, 41.0)))
        rig.eng.rules.lap_complete(10)
        rig.feed(S.car_damage(rig.h(P.PACKET_CAR_DAMAGE), wear=(38.0, 39.0, 40.0, 43.5)))
        rig.eng.rules.lap_complete(11)
        self.assertEqual([c.text for c in rig.calls.queue if c.key == "wear"],
                         ["Tyres 40 percent worn, about 2.1 a lap. Front right's the worst."])

    def test_short_on_fuel(self):
        rig = bahrain(session_type=RACE)
        frame(rig, 100)
        st = bytearray(S.car_status(rig.h(P.PACKET_CAR_STATUS)))
        import struct
        car = list(P.CAR_STATUS.unpack_from(st, 29))
        car[7] = -0.6  # fuel remaining laps (MFD delta)
        P.CAR_STATUS.pack_into(st, 29, *car)
        rig.feed(bytes(st))
        rig.eng.rules.lap_complete(5)
        self.assertEqual([c.text for c in rig.calls.queue if c.key == "fuel"],
                         ["Fuel's minus 0.6 laps. Lift and coast into the big stops."])

    def test_battery_low(self):
        rig = bahrain(session_type=RACE)
        rig.feed(S.car_status(rig.h(P.PACKET_CAR_STATUS), ers=0.3e6))
        frame(rig, 100)
        self.assertEqual([c.text for c in rig.calls.queue if c.key == "battery"],
                         ["Battery's low, 7 percent. Harvest for a lap."])


if __name__ == "__main__":
    unittest.main()
