"""Milestone 3 rules engine: fast, local checks on the car, no AI.

Thresholds come from real F1 23 sessions (Melbourne time trial, ABS off;
two Bahrain qualifying sessions, ABS on):

  Lock-ups: normal hard braking keeps the wheel slip ratio around -0.02 to
    -0.04. A lock-up is slip below -0.3 for at least 0.1 s, or below -0.5 for
    0.05 s, with the brake on, above 60 km/h. Real ones: front left -0.65 into
    Turn 3 (short and sharp), both fronts -0.9 for 0.65 s. ABS blips (-0.2 to
    -0.48, under 0.15 s) don't count.
  Wheelspin: rear slip above +0.2 for at least 0.1 s on the throttle, above
    60 km/h. Real ones: 1 s of it out of Bahrain Turn 8 in 2nd, and the
    0.57 s at 174 km/h out of Turn 11 that started a spin.
  Tyre carcass temps on a push lap: 98-108 C on softs. Overheating is a
    10 s average over 112 C, cooling under 85 C. Time trial doesn't simulate
    tyre temperature (it's fixed at 100), wear, fuel or ERS, so those rules
    are off there.
  Brakes: 700-770 C typical, peaks about 1050 C, so "hot brakes" doesn't
    happen in normal driving. Only cold brakes behind the safety car are called.
  Wear, fuel and ERS rules are for races, and not yet checked against a
    recorded race.

Incidents (lock-ups, wheelspin) are kept per lap so the qualifying debrief
and the spin call can say what happened. Ones that are part of a spin (car
more than 30 degrees sideways) aren't coached; they explain the spin instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .calls import P2, P3, CallManager
from .corners import corner_into, corner_out_of
from .state import SessionState
from .timing import body_slip_deg

LOCK_SLIP = -0.3
SPIN_SLIP = 0.2
MIN_EPISODE_S = 0.1
SHARP_LOCK_SLIP = -0.5    # ...or a short, sharp one: this deep for SHARP_LOCK_S
SHARP_LOCK_S = 0.05
MIN_SPEED_KPH = 60
INCIDENT_GAP_S = 0.4      # wheels letting go within this of each other: one incident
BIG_LOCK_SLIP = -0.8
BIG_LOCK_S = 0.3
SIDEWAYS_DEG = 30.0       # an incident with the car this sideways is part of a spin
TYRE_HOT_C = 112
TYRE_COLD_C = 85
TYRE_WINDOW_S = 10.0
TYRE_CALL_COOLDOWN_S = 120.0
BRAKES_COLD_C = 350
WEAR_MILESTONES = (40, 60, 75)
FUEL_SHORT_LAPS = -0.3
BATTERY_LOW_PCT = 10
PATTERN_LOCKS = 3         # a wheel locking this often (across corners) is a pattern worth a call
PATTERN_CALLS_MAX = 2     # per wheel per session; after that it's in the debriefs
PATTERN_COOLDOWN_S = 90.0 # between pattern calls, either wheel
BIAS_MOVED = 2            # bias moved this much since the last call: you've tried it
WHEELS = ("rear left", "rear right", "front left", "front right")  # game order RL RR FL FR


@dataclass
class Incident:
    kind: str                 # "lockup" or "wheelspin"
    lap: int
    start: float              # clock time
    distance: float
    corner: str | None
    wheels: set[int] = field(default_factory=set)
    worst: float = 0.0        # most extreme slip ratio
    longest_s: float = 0.0
    sideways: bool = False    # part of a spin
    end: float = 0.0

    @property
    def big(self) -> bool:
        return self.kind == "lockup" and self.worst <= BIG_LOCK_SLIP and self.longest_s >= BIG_LOCK_S

    def wheels_text(self) -> str:
        w = self.wheels
        if w == {2, 3}:
            return "both fronts"
        if w == {0, 1}:
            return "both rears"
        if len(w) > 2:
            return "the fronts" if {2, 3} <= w else "the rears"
        if len(w) == 1:
            return "the " + WHEELS[next(iter(w))]
        return "the " + " and ".join(WHEELS[i] for i in sorted(w))


class RulesEngine:
    def __init__(self, state: SessionState, calls: CallManager):
        self.state = state
        self.calls = calls
        self.reset()

    def reset(self) -> None:
        self.incidents: list[Incident] = []
        self._open: dict[str, Incident] = {}
        self._episode: dict[tuple[str, int], float] = {}   # (kind, wheel) -> start time
        self._last_mx = None
        self._corner_counts: dict[tuple[str, str], int] = {}
        self._tyre_samples: list[tuple[float, float, float]] = []  # (t, fronts, rears)
        self._last_tyre_sample = -1e9
        self._last_tyre_call = -1e9
        self._cold_brakes_since: float | None = None
        self._last_brake_call = -1e9
        self._wear_said: set[int] = set()
        self._last_fuel_call_lap = -99
        self._battery_low = False
        self._wear_prev: tuple | None = None
        self._lock_counts: dict[int, int] = {}
        self._pattern_said: dict[int, int] = {}
        self._pattern_calls: dict[int, int] = {}
        self._pattern_bias: dict[int, int] = {}
        self._last_pattern_call = -1e9

    # -- helpers -----------------------------------------------------------------
    @property
    def mode(self) -> str:
        return self.calls.mode

    def _time_trial(self) -> bool:
        s = self.state.session
        return bool(s) and s["session_type_name"] == "time_trial"

    def _on_track(self) -> bool:
        lap = self.state.lap
        return bool(lap) and lap["driver_status"] != 0 and lap["pit_status"] == 0

    def _under_sc(self) -> bool:
        s = self.state.session
        return bool(s) and s.get("safety_car_status") in (1, 2)

    def _track_pos(self) -> float:
        """Lap distance, with the out-lap's negative distance wrapped round."""
        d = self.state.lap["lap_distance"]
        track = (self.state.session or {}).get("track_length") or 0
        return d + track if d < 0 and track else d

    def recent(self, since: float, until: float) -> list[Incident]:
        """Incidents (finished or still going) that started in this window."""
        found = self.incidents + list(self._open.values())
        return sorted((i for i in found if since <= i.start <= until), key=lambda i: i.start)

    def on_laps(self, laps: set[int]) -> list[Incident]:
        return [i for i in self.incidents if i.lap in laps and not i.sideways]

    # -- per packet ----------------------------------------------------------------
    def update(self) -> None:
        s = self.state
        if not s.lap or not s.telemetry or not s.session:
            return
        now = self.calls.clock()
        if s.motion_ex is not None and s.motion_ex is not self._last_mx:
            self._last_mx = s.motion_ex
            self._slip(now)
        self._close_incidents(now)
        if not self._time_trial():
            self._tyre_temps(now)
            self._cold_brakes(now)
            self._battery()

    # -- lock-ups and wheelspin --------------------------------------------------
    def _slip(self, now: float) -> None:
        s = self.state
        t = s.telemetry
        slip = s.motion_ex["wheel_slip_ratio"]
        live = self._on_track() and t["speed_kph"] >= MIN_SPEED_KPH
        body = body_slip_deg(s) or 0.0
        braking, throttle = t["brake"] > 0.1, t["throttle"] > 0.5
        checks = [("lockup", w, slip[w] < LOCK_SLIP and braking, MIN_EPISODE_S) for w in range(4)]
        checks += [("lockup_sharp", w, slip[w] < SHARP_LOCK_SLIP and braking, SHARP_LOCK_S)
                   for w in range(4)]
        checks += [("wheelspin", w, slip[w] > SPIN_SLIP and throttle, MIN_EPISODE_S)
                   for w in (0, 1)]
        for kind, w, on, needed in checks:
            key = (kind, w)
            if live and on:
                start = self._episode.setdefault(key, now)
                if now - start >= needed:
                    self._add(kind.replace("_sharp", ""), w, now, start, slip[w], body)
            else:
                self._episode.pop(key, None)

    def _add(self, kind: str, wheel: int, now: float, start: float, slip: float,
             body: float) -> None:
        inc = self._open.get(kind)
        if inc is None:
            pos = self._track_pos()
            track = self.state.session["track_id"]
            corner = corner_into(track, pos) if kind == "lockup" else corner_out_of(track, pos)
            inc = Incident(kind, self.state.lap["current_lap_num"], start, pos, corner)
            self._open[kind] = inc
        inc.wheels.add(wheel)
        inc.worst = min(inc.worst, slip) if kind == "lockup" else max(inc.worst, slip)
        inc.longest_s = max(inc.longest_s, now - start)
        inc.sideways = inc.sideways or body > SIDEWAYS_DEG
        inc.end = now

    def _close_incidents(self, now: float) -> None:
        for kind, inc in list(self._open.items()):
            if any(k.replace("_sharp", "") == kind for k, _ in self._episode) \
                    or now - inc.end < INCIDENT_GAP_S:
                continue
            del self._open[kind]
            self.incidents.append(inc)
            if not inc.sideways:
                self._coach(inc)

    def _coach(self, inc: Incident) -> None:
        if self._under_sc():
            return  # cold tyres behind the safety car: not a driving lesson
        where = inc.corner
        n = 1
        if where:
            k = (inc.kind, where)
            n = self._corner_counts[k] = self._corner_counts.get(k, 0) + 1
        pattern = self._lock_pattern(inc) if inc.kind == "lockup" else None
        if self.mode == "qualifying" or self.calls.opening:
            return  # qualifying: the in-lap debrief lists these; race start: not now
        if pattern:
            return  # said as a pattern, with advice
        if inc.kind == "lockup" and not inc.big and n < 2:
            return  # one small lock-up: kept for the lap debrief, not worth the radio
        if inc.kind == "lockup":
            into = f" into {where}" if where else ""
            text = f"Big lock-up, {inc.wheels_text()},{into}." if inc.big else \
                f"Locked {inc.wheels_text()}{into}."
            text = text.replace(",.", ".")
            if n == 2:
                text += f" That's twice at {where}. Ease the first squeeze on the brake."
            elif n >= 3:
                text += f" Again at {where}. Brake a touch earlier and lighter."
        else:
            text = "Wheelspin" + (f" out of {where}." if where else ".")
            low_gear = self.state.telemetry and self.state.telemetry["gear"] <= 3
            if n >= 2:
                text += f" Keeps stepping out at {where}. Short-shift." if low_gear else \
                    f" Keeps stepping out at {where}. Wait for the car to straighten."
            else:
                text += " Squeeze the throttle."
        self.calls.say(text, P3, key=f"coach_{inc.kind}", expires_s=20)

    def _lock_pattern(self, inc: Incident) -> bool:
        """Same wheel locking again and again: say it once, with what to change.
        Real Montreal race: front right locked 6 times in 5 laps in 4 corners,
        brake bias 63% front."""
        said = False
        for w in inc.wheels:
            n = self._lock_counts[w] = self._lock_counts.get(w, 0) + 1
            if n >= PATTERN_LOCKS and n >= self._pattern_said.get(w, 0) + PATTERN_LOCKS:
                self._pattern_said[w] = n
                now = self.calls.clock()
                if self.mode != "qualifying" and not self.calls.opening \
                        and self._pattern_calls.get(w, 0) < PATTERN_CALLS_MAX \
                        and now - self._last_pattern_call >= PATTERN_COOLDOWN_S:
                    self._pattern_calls[w] = self._pattern_calls.get(w, 0) + 1
                    self._last_pattern_call = now
                    self._say_pattern(w, n)
                said = True
        return said

    def _say_pattern(self, wheel: int, n: int) -> None:
        corners = []
        for i in self.incidents + [x for x in self._open.values()]:
            if i.kind == "lockup" and wheel in i.wheels and i.corner and i.corner not in corners:
                corners.append(i.corner)
        st = self.state.status
        bias = st["front_brake_bias"] if st else None
        abs_on = bool(st and st["anti_lock_brakes"])
        front = wheel in (2, 3)
        text = f"{WHEELS[wheel].capitalize()}'s locked {n} times now"
        if corners:
            text += ", " + self.summary_corners(corners[:3])
        text += "."
        # Real Las Vegas weekend: told "two clicks back" four times as the
        # bias went 63, 61, 59, with the fronts still locking. Once you've
        # moved it, it's the braking, not the bias.
        before = self._pattern_bias.get(wheel)
        moved = before is not None and bias is not None and \
            (before - bias if front else bias - before) >= BIAS_MOVED
        repeat = wheel in self._pattern_bias  # bias advice already given for this wheel
        if bias is not None and not abs_on and not moved and not repeat:
            direction = "back" if front else "forward"
            text += f" Bias is {bias}, try a couple of clicks {direction}."
            text += " And ease the first squeeze on the brake." if front else \
                " And less brake as you turn in."
        elif moved:
            text += f" Bias is {bias} now, so it's the braking: brake a touch earlier, " \
                    "and squeeze it on." if front else \
                f" Bias is {bias} now, so it's the braking: less brake as you turn in."
        else:
            text += " Ease the first squeeze on the brake." if front else \
                " Less brake as you turn in."
            if repeat:
                text = text.replace("'s locked ", "'s still locking, ", 1)
        if bias is not None:
            self._pattern_bias.setdefault(wheel, bias)
        facts = {"wheel": WHEELS[wheel], "lock_ups_this_session": n, "corners": corners,
                 "front_brake_bias_pct": bias, "abs": abs_on,
                 "advice_basis": "more front bias locks the fronts sooner; less locks the rears"}
        if moved:
            facts["bias_already_moved_from"] = before
            facts["advice_basis"] = "bias already moved; don't suggest moving it again, it's technique"
        coach = getattr(self, "coach", None)
        if coach is not None:
            coach.say("lockup_pattern", facts, text, P2, key="lock_pattern", expires_s=45)
        else:
            self.calls.say(text, P2, key="lock_pattern", expires_s=45)

    @staticmethod
    def summary_corners(names: list[str]) -> str:
        if len(names) == 1:
            return names[0]
        return ", ".join(names[:-1]) + " and " + names[-1]

    # -- temperatures ----------------------------------------------------------------
    def _tyre_temps(self, now: float) -> None:
        s = self.state
        lap = s.lap
        if not self._on_track() or lap["driver_status"] not in (1, 4) \
                or s.telemetry["speed_kph"] < 100:
            self._tyre_samples.clear()
            return
        if now - self._last_tyre_sample < 1.0:
            return
        self._last_tyre_sample = now
        inner = s.telemetry["tyres_inner_temperature"]  # RL RR FL FR
        self._tyre_samples.append((now, (inner[2] + inner[3]) / 2, (inner[0] + inner[1]) / 2))
        self._tyre_samples = [x for x in self._tyre_samples if now - x[0] <= TYRE_WINDOW_S]
        if len(self._tyre_samples) < TYRE_WINDOW_S * 0.8 or \
                now - self._last_tyre_call < TYRE_CALL_COOLDOWN_S:
            return
        fronts = sum(x[1] for x in self._tyre_samples) / len(self._tyre_samples)
        rears = sum(x[2] for x in self._tyre_samples) / len(self._tyre_samples)
        hot = [(n, v) for n, v in (("Fronts", fronts), ("Rears", rears)) if v > TYRE_HOT_C]
        cold = [(n, v) for n, v in (("Fronts", fronts), ("Rears", rears)) if v < TYRE_COLD_C]
        if hot:
            name, v = max(hot, key=lambda x: x[1])
            fix = "Manage the traction out of the slow corners." if name == "Rears" else \
                "Less sliding on entry."
            text = f"{name} overheating, {v:.0f} degrees. {fix}"
        elif cold:
            name, v = min(cold, key=lambda x: x[1])
            text = f"{name} cooling, {v:.0f} degrees. Lean on them to get the heat back."
        else:
            return
        self._last_tyre_call = now
        self.calls.say(text, P3, key="tyre_temp", expires_s=30)

    def _cold_brakes(self, now: float) -> None:
        s = self.state
        sc = s.session.get("safety_car_status", 0)
        hottest = max(s.telemetry["brakes_temperature"])
        if sc in (1, 2) and self._on_track() and hottest < BRAKES_COLD_C:
            if self._cold_brakes_since is None:
                self._cold_brakes_since = now
            if now - self._cold_brakes_since >= 10 and now - self._last_brake_call > 90:
                self._last_brake_call = now
                self.calls.say(f"Brakes are cold, {hottest} degrees. Keep some heat in them.",
                               P2, key="brakes_cold", expires_s=20)
        else:
            self._cold_brakes_since = None

    # -- race: battery, wear and fuel --------------------------------------------
    def _battery(self) -> None:
        st = self.state.status
        if not st or self.mode != "race" or not self._on_track():
            return
        pct = st["ers_store_energy"] / 4e6 * 100
        if pct < BATTERY_LOW_PCT and not self._battery_low:
            self._battery_low = True
            self.calls.say(f"Battery's low, {int(pct)} percent. Harvest for a lap.", P2,
                           key="battery", expires_s=30)
        elif pct > BATTERY_LOW_PCT + 15:
            self._battery_low = False

    @staticmethod
    def summary(incidents: list[Incident]) -> str:
        """'Lock-ups into Turns 1 and 10. Wheelspin out of Turn 8.'"""
        def corners(kind):
            seen = []
            for i in incidents:
                if i.kind == kind and i.corner and i.corner not in seen:
                    seen.append(i.corner)
            return seen

        def join(names):
            nums = [n.replace("Turns ", "").replace("Turn ", "") for n in names]
            if len(names) == 1:
                return names[0]
            return "Turns " + ", ".join(nums[:-1]) + " and " + nums[-1]

        parts = []
        locks, spins = corners("lockup"), corners("wheelspin")
        if locks:
            parts.append(f"{'Lock-up' if len(locks) == 1 else 'Lock-ups'} into {join(locks[:3])}.")
        if spins:
            parts.append(f"Wheelspin out of {join(spins[:3])}.")
        return " ".join(parts)

    def lap_complete(self, lap_num: int) -> None:
        """Race checks once a lap: wear milestones and fuel."""
        s = self.state
        wear_last_lap, self._wear_prev = self._wear_prev, \
            (tuple(s.damage["tyres_wear"]) if s.damage else None)
        if self.mode != "race" or self._time_trial():
            return
        if s.damage:
            wear = s.damage["tyres_wear"]
            avg = sum(wear) / 4
            for m in WEAR_MILESTONES:
                if avg >= m and m not in self._wear_said:
                    self._wear_said.update(x for x in WEAR_MILESTONES if x <= avg)
                    worst = max(range(4), key=lambda i: wear[i])
                    rate = ""
                    if wear_last_lap:
                        per_lap = avg - sum(wear_last_lap) / 4
                        if per_lap > 0:
                            rate = f", about {per_lap:.1f} a lap"
                    self.calls.say(f"Tyres {avg:.0f} percent worn{rate}. "
                                   f"{WHEELS[worst].capitalize()}'s the worst.", P2,
                                   key="wear", expires_s=60)
                    break
        st = s.status
        if st and lap_num >= 2 and lap_num - self._last_fuel_call_lap >= 3:
            fuel = st["fuel_remaining_laps"]
            if fuel < FUEL_SHORT_LAPS:
                self._last_fuel_call_lap = lap_num
                self.calls.say(f"Fuel's minus {abs(fuel):.1f} laps. "
                               "Lift and coast into the big stops.", P2, key="fuel", expires_s=60)
