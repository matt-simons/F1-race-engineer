"""Impacts and damage calls."""

import unittest

from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P1, P2

from tests.test_timing import Rig

RACE, SHORT_QUALI = 10, 8
NORMAL_PSI = (20.2, 20.2, 22.7, 22.7)  # RL RR FL FR, from real F1 23 sessions


def damage(rig, **parts):
    rig.feed(S.car_damage(rig.h(P.PACKET_CAR_DAMAGE), **parts))


def collision(rig, a, b):
    rig.feed(S.event(rig.h(P.PACKET_EVENT), "COLL", bytes([a, b])))


def telemetry(rig, speed_kph, pressure=NORMAL_PSI, dt=1 / 60):
    rig.t += dt
    rig.feed(S.car_telemetry(S.header(P.PACKET_CAR_TELEMETRY, rig.t, rig.frame + 1),
                             speed=speed_kph, pressure=pressure))
    rig.frame += 1


def lap(rig, status=4, pit=0):
    rig.feed(S.lap_data(S.header(P.PACKET_LAP_DATA, rig.t, rig.frame + 1),
                        driver_status=status, pit_status=pit, others={}))
    rig.frame += 1


def calls(rig, key="damage"):
    return [(c.text, c.priority) for c in rig.calls.queue if c.key == key]


class TestDamage(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(session_type=RACE)
        self.rig.drive(status=4)
        damage(self.rig)  # baseline: no damage

    def settle(self, seconds=3.1):
        self.rig.t += seconds
        self.rig.drive(status=4)

    def test_heavy_front_wing_in_a_race(self):
        damage(self.rig, front_left_wing=12)
        self.rig.t += 1.5
        damage(self.rig, front_left_wing=34)  # a crash shows up over a few packets
        self.rig.t += 1.0
        self.rig.drive(status=4)
        self.assertEqual(calls(self.rig), [])  # still settling
        self.settle()
        self.assertEqual(calls(self.rig), [
            ("Front wing damage, left side, 34 percent. Box this lap, new nose.", P1)])

    def test_wing_gone_with_a_lap_to_go_stays_out(self):
        # Real Las Vegas: wing off on lap 12 of 13, P4, Albon 0.9 behind.
        self.rig.state.session["total_laps"] = 13
        self.rig.drive(lap=12, status=4)
        damage(self.rig, front_left_wing=100, front_right_wing=100)
        self.rig.t += 3.1
        self.rig.drive(lap=12, status=4)
        self.assertEqual(calls(self.rig), [("We've lost the front wing. Stay out, bring it home.", P1)])

    def test_minor_front_wing(self):
        damage(self.rig, front_right_wing=4)
        self.settle()
        self.assertEqual(calls(self.rig),
                         [("Bit of front wing damage, 4 percent. We can live with it.", P2)])

    def test_floor_and_diffuser(self):
        damage(self.rig, floor=15, diffuser=8)
        self.settle()
        self.assertEqual(calls(self.rig), [
            ("Floor and diffuser damage, 15 percent. You'll be down on downforce.", P2)])

    def test_mechanical_damage_is_urgent(self):
        damage(self.rig, gearbox=12, ers_fault=1)
        self.settle()
        self.assertEqual(calls(self.rig), [
            ("Gearbox damage, 12 percent. Easy on the downshifts. ERS fault, no deployment.", P1)])

    def test_engine_failure(self):
        damage(self.rig, engine_blown=1)
        self.settle()
        self.assertEqual(calls(self.rig),
                         [("Engine's gone. Park it safely, off the racing line.", P1)])

    def test_collision_with_damage(self):
        collision(self.rig, 0, 2)
        damage(self.rig, front_left_wing=8, front_right_wing=15)
        self.settle()
        self.assertEqual(calls(self.rig), [
            ("Contact with Russell. Front wing damage, both sides, 15 percent. "
             "You'll have understeer.", P2)])

    def test_collision_no_damage(self):
        collision(self.rig, 1, 0)
        collision(self.rig, 1, 0)  # the game repeats it while the cars touch
        self.settle()
        self.assertEqual(calls(self.rig), [("Contact with Sainz. No damage showing.", P2)])

    def test_other_cars_colliding_is_ignored(self):
        collision(self.rig, 1, 2)
        self.settle()
        self.assertEqual(calls(self.rig), [])

    def test_repaired_while_waiting_is_dropped(self):
        damage(self.rig, front_left_wing=40)
        self.settle()
        self.assertEqual(len(calls(self.rig)), 1)
        # Repaired before it got a quiet moment: don't say it.
        lap(self.rig, status=2, pit=2)
        damage(self.rig)
        self.rig.drive(status=2)
        self.rig.calls.tick()
        self.assertEqual(calls(self.rig), [])

    def test_new_nose_in_the_pits(self):
        damage(self.rig, front_left_wing=40)
        self.settle()
        self.rig.calls.cancel("damage")
        lap(self.rig, status=4, pit=2)
        damage(self.rig)
        lap(self.rig, status=4, pit=2)
        self.assertEqual(calls(self.rig, "nose"), [("New nose fitted.", P2)])
        damage(self.rig, front_left_wing=5)  # after the repair, new damage counts again
        self.settle()
        self.assertEqual(len(calls(self.rig)), 1)

    def test_damage_ends_a_qualifying_push_lap(self):
        rig = Rig(session_type=SHORT_QUALI)
        rig.drive(status=1)
        damage(rig)
        damage(rig, front_left_wing=18)
        rig.t += 3.1
        rig.drive(status=1)
        self.assertFalse(rig.calls.on_push_lap())
        self.assertEqual(calls(rig), [
            ("Front wing damage, left side, 18 percent. You'll have understeer. "
             "That lap's gone.", P2)])


class TestBigHits(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(session_type=RACE)
        lap(self.rig, status=4)
        for _ in range(5):
            telemetry(self.rig, 250)

    def test_into_the_wall(self):
        telemetry(self.rig, 120)  # 130 km/h gone in one sample: ~60 g
        telemetry(self.rig, 5)
        self.assertEqual(calls(self.rig, "crash"), [("Big hit. You OK?", P1)])
        # Only once a session
        for _ in range(5):
            telemetry(self.rig, 250)
        telemetry(self.rig, 100)
        telemetry(self.rig, 0)
        self.assertEqual(len(calls(self.rig, "crash")), 1)

    def test_hit_but_limping_on(self):
        telemetry(self.rig, 110)
        for _ in range(200):  # 3+ s, not picking up speed
            telemetry(self.rig, 100)
        self.assertEqual(calls(self.rig, "crash"), [("Big hit. You OK?", P1)])

    def test_big_moment_but_kept_going(self):
        telemetry(self.rig, 110)
        for v in range(110, 250, 2):
            telemetry(self.rig, v)
        self.assertEqual(calls(self.rig, "crash"), [])

    def test_game_braking_for_pit_entry_is_not_a_crash(self):
        # Real F1 23: on the in-lap the game takes over at pit entry and brakes
        # 255 -> 80 km/h in 0.2 s (up to 59 g), then pit status goes to 1.
        lap(self.rig, status=2)
        for v in (230, 188, 170, 141, 129, 108, 99, 86):
            telemetry(self.rig, v)
        lap(self.rig, status=2, pit=1)
        for _ in range(200):
            telemetry(self.rig, 80)
        self.assertEqual(calls(self.rig, "crash"), [])

    def test_flying_start_is_not_a_crash(self):
        # Time trial: the car appears on track at 209 km/h (269 g of acceleration).
        rig = Rig(session_type=13)
        lap(rig, status=1)
        telemetry(rig, 0)
        telemetry(rig, 209)
        for _ in range(200):
            telemetry(rig, 209)
        self.assertEqual(calls(rig, "crash"), [])

    def test_crash_ends_a_qualifying_push_lap(self):
        rig = Rig(session_type=SHORT_QUALI)
        lap(rig, status=1)
        telemetry(rig, 250)
        telemetry(rig, 90)
        telemetry(rig, 0)
        self.assertFalse(rig.calls.on_push_lap())


class TestPunctures(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(session_type=RACE)
        lap(self.rig, status=4)

    def run_for(self, seconds, pressure):
        for _ in range(int(seconds * 60)):
            telemetry(self.rig, 250, pressure=pressure)

    def test_front_left_puncture(self):
        self.run_for(1, NORMAL_PSI)
        self.run_for(1, (20.2, 20.2, 15.0, 22.7))
        self.assertEqual(calls(self.rig, "puncture_2"), [])  # must hold for 2 s
        self.run_for(1.5, (20.2, 20.2, 12.0, 22.7))
        self.assertEqual(calls(self.rig, "puncture_2"), [("Puncture, front left. Box this lap.", P1)])

    def test_normal_pressures_are_fine(self):
        # The real range across three sessions: fronts 20.9-23.1, rears 18.8-20.8,
        # but both tyres on an axle always together.
        self.run_for(3, (18.8, 18.8, 20.9, 20.9))
        self.run_for(3, (20.8, 20.7, 23.1, 23.0))
        self.assertEqual([c for c in self.rig.calls.queue if c.key.startswith("puncture")], [])

    def test_all_four_identical_is_ignored(self):
        self.run_for(3, (5.0, 5.0, 5.0, 5.0))
        self.assertEqual([c for c in self.rig.calls.queue if c.key.startswith("puncture")], [])

    def test_puncture_in_qualifying_loses_the_lap(self):
        rig = Rig(session_type=SHORT_QUALI)
        lap(rig, status=1)
        for _ in range(150):
            telemetry(rig, 250, pressure=(20.2, 9.0, 22.7, 22.7))
        self.assertEqual(calls(rig, "puncture_1"),
                         [("Puncture, rear right. That lap's gone, bring it in.", P1)])
        self.assertFalse(rig.calls.on_push_lap())


if __name__ == "__main__":
    unittest.main()
