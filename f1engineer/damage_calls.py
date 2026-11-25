"""Impacts and damage: what broke, how badly, and what to do about it.

Approach borrowed from Crew Chief's DamageReporting (the long-running open
source sim engineer), adapted to what F1 23 actually sends:

  - Damage: the car damage packet. Any part going up starts an incident;
    changes are gathered for 3 s so a crash is one call, not several.
  - Contact: the game's COLL event. If no damage shows within 3 s, it's
    "no damage showing".
  - Big hit: a sudden drop in car speed (over 25 g between telemetry samples),
    confirmed only if the car then stops or doesn't pick up speed within 3 s,
    and cancelled if the car goes into the pits in that time: when you head
    for the pits the game takes the car over and brakes it at ~50 g, which
    is not a crash. Said at most once a session. (Crew Chief uses 40 g; F1 23
    driving peaks under 9 g, so 25 g is plenty and catches lighter hits.)
    The G sensor is not used: it reads 30-40 g when the car is placed in the
    pit box.
  - Puncture: tyre pressure. F1 23 keeps both tyres on an axle within 0.1 psi
    of each other, so one tyre 5 psi under its partner (or under 14 psi), for
    2 s, is a puncture. Samples with all four pressures identical are ignored
    (Crew Chief's sanity check). Not yet seen in a real recording.
  - Each damage call is checked again just before it's spoken, and dropped if
    the car has been repaired meanwhile. A repaired front wing in the pits is
    "new nose fitted".
"""

from __future__ import annotations

from typing import Any

from .calls import P1, P2, CallManager
from .state import SessionState

SETTLE_S = 3.0           # gather damage this long after the first change
CONTACT_WAIT_S = 3.0     # after a collision, wait this long for damage to show
SAME_CONTACT_S = 5.0     # repeat COLL events with the same car within this are one contact
CRASH_DECEL_G = 25.0
CRASH_WATCH_S = 3.0      # after a big deceleration: stopped, or not picking up speed?
CRASH_STOPPED_MS = 3.0
CRASH_REACCEL_MS = 5.0
PUNCTURE_DROP_PSI = 5.0
PUNCTURE_MIN_PSI = 14.0
PUNCTURE_HOLD_S = 2.0
MINOR_PCT = 10           # under this a wing is "a bit of damage, we can live with it"
BOX_MIN_LAPS_LEFT = 3  # fewer laps left than this: not worth a stop
HEAVY_WING_PCT = 30      # from here a front wing needs changing
AERO_LOSS_PCT = 10       # floor / diffuser / sidepod damage you'll feel
MECHANICAL_STEP_PCT = 5  # gearbox / engine damage going up by this much is worth a call

PARTS = ("front_left_wing_damage", "front_right_wing_damage", "rear_wing_damage",
         "floor_damage", "diffuser_damage", "sidepod_damage", "gearbox_damage", "engine_damage")
FLAGS = ("drs_fault", "ers_fault", "engine_blown", "engine_seized")
WHEEL_NAMES = ("rear left", "rear right", "front left", "front right")  # game order RL RR FL FR
AXLES = ((0, 1), (2, 3))


class DamageCalls:
    def __init__(self, state: SessionState, calls: CallManager):
        self.state = state
        self.calls = calls
        self.reset()

    def reset(self) -> None:
        self._baseline: dict[str, Any] | None = None
        self._gather_until: float | None = None
        self._start: dict[str, Any] | None = None   # damage before this incident
        self._contact: int | None = None            # car touched in this incident
        self._contact_said: tuple[int, float] | None = None
        self._repairs = 0
        self._last_tel: tuple[dict, float, float] | None = None  # (sample, session_time, m/s)
        self._crash: dict[str, float] | None = None
        self._crash_said = False
        self._low_since: dict[int, float] = {}
        self._puncture_said: set[int] = set()

    @property
    def mode(self) -> str:
        return self.calls.mode

    def _on_track(self) -> bool:
        lap = self.state.lap
        return bool(lap) and lap["driver_status"] != 0 and lap["pit_status"] == 0

    def _lose_push_lap(self) -> bool:
        lap = self.state.lap
        if self.mode == "qualifying" and lap and lap["driver_status"] == 1:
            self.calls.lost_laps.add(lap["current_lap_num"])
            return True
        return False

    # -- inputs ----------------------------------------------------------------
    def on_event(self, e: dict[str, Any]) -> None:
        if e["code"] != "COLL":
            return
        me = self.state.player_idx
        if me not in (e.get("vehicle1_idx"), e.get("vehicle2_idx")):
            return
        other = e["vehicle2_idx"] if e["vehicle1_idx"] == me else e["vehicle1_idx"]
        now = self.calls.clock()
        if self._contact_said and self._contact_said[0] == other \
                and now - self._contact_said[1] < SAME_CONTACT_S:
            return
        self._contact = other
        self._contact_said = (other, now)
        self._open_incident(now, CONTACT_WAIT_S)

    def update(self) -> None:
        now = self.calls.clock()
        self._check_crash(now)
        self._check_puncture(now)
        dmg = self.state.damage
        if not dmg:
            return
        snap = {k: dmg[k] for k in PARTS + FLAGS}
        if self._baseline is None:
            self._baseline = snap
            return
        worse = any(snap[k] > self._baseline[k] for k in PARTS) or \
            any(snap[k] and not self._baseline[k] for k in FLAGS)
        if worse and self._gather_until is None:
            self._open_incident(now, SETTLE_S)
        elif self._gather_until is None and \
                any(snap[k] < self._baseline[k] for k in PARTS + FLAGS):
            self._repaired(snap)
        if self._gather_until is not None and now >= self._gather_until:
            self._close_incident(snap)

    # -- big hits ----------------------------------------------------------------
    def _check_crash(self, now: float) -> None:
        s = self.state
        t = s.telemetry
        if not t:
            return
        speed = t["speed_kph"] / 3.6
        if self._crash is not None:
            c = self._crash
            if not self._on_track():
                self._crash = None  # the game took the car into the pits
            elif speed < CRASH_STOPPED_MS or (now - c["at"] >= CRASH_WATCH_S
                                              and speed <= c["speed"] + CRASH_REACCEL_MS):
                self._crash = None
                self._big_hit()
            elif now - c["at"] >= CRASH_WATCH_S:
                self._crash = None  # kept going: a moment, not a crash
        if self._last_tel and self._last_tel[0] is not t:
            dt = s.session_time - self._last_tel[1]
            if 0 < dt < 0.2:
                decel = (self._last_tel[2] - speed) / dt
                if decel > CRASH_DECEL_G * 9.81 and self._on_track() and self._crash is None \
                        and not self._crash_said:
                    self._crash = {"at": now, "speed": speed}
                    if speed < CRASH_STOPPED_MS:
                        self._crash = None
                        self._big_hit()
        self._last_tel = (t, s.session_time, speed)

    def _big_hit(self) -> None:
        if self._crash_said:
            return
        self._crash_said = True
        self._lose_push_lap()
        self.calls.say("Big hit. You OK?", P1, key="crash")

    # -- punctures ---------------------------------------------------------------
    def _check_puncture(self, now: float) -> None:
        t = self.state.telemetry
        if not t or not self._on_track():
            self._low_since.clear()
            return
        p = t["tyres_pressure"]
        if len(set(p)) == 1:
            return  # all four identical: not real data
        low = set()
        for a, b in AXLES:
            for w, partner in ((a, b), (b, a)):
                if p[w] < PUNCTURE_MIN_PSI or p[partner] - p[w] >= PUNCTURE_DROP_PSI:
                    low.add(w)
        for w in list(self._low_since):
            if w not in low:
                del self._low_since[w]
                self._puncture_said.discard(w)  # pressure back: new tyre fitted
        for w in low:
            since = self._low_since.setdefault(w, now)
            if now - since >= PUNCTURE_HOLD_S and w not in self._puncture_said:
                self._puncture_said.add(w)
                self._puncture(w)

    def _puncture(self, wheel: int) -> None:
        where = WHEEL_NAMES[wheel]
        if self._lose_push_lap():
            tail = "That lap's gone, bring it in."
        elif self.mode == "race":
            tail = "Box this lap."
        else:
            tail = "Bring it in."
        self.calls.say(f"Puncture, {where}. {tail}", P1, key=f"puncture_{wheel}",
                       valid=lambda: wheel in self._low_since)

    # -- damage incidents ----------------------------------------------------------
    def _open_incident(self, now: float, wait: float) -> None:
        if self._gather_until is None:
            self._start = dict(self._baseline) if self._baseline else None
            self._gather_until = now + wait
        else:
            self._gather_until = max(self._gather_until, now + wait)

    def _close_incident(self, snap: dict[str, Any]) -> None:
        start = self._start or snap
        contact = self._contact
        self._gather_until = None
        self._contact = None
        self._baseline = snap
        text, urgent, lap_gone = self.describe(start, snap)
        prefix = f"Contact with {self._name(contact)}. " if contact is not None else ""
        if not text:
            if contact is not None:
                self.calls.say(prefix + "No damage showing.", P2, key="damage", expires_s=20)
            return
        if lap_gone and self._lose_push_lap():
            text += " That lap's gone."
        repairs = self._repairs
        self.calls.say(prefix + text, P1 if urgent else P2, key="damage", expires_s=30,
                       valid=lambda: self._repairs == repairs)

    def _repaired(self, snap: dict[str, Any]) -> None:
        """Damage went down: a repair in the pits, or a flashback."""
        before = self._baseline
        self._baseline = snap
        self._repairs += 1
        lap = self.state.lap
        in_pits = bool(lap) and (lap["pit_status"] != 0 or lap["driver_status"] == 0)
        wings = ("front_left_wing_damage", "front_right_wing_damage")
        if in_pits and any(before[k] > 0 for k in wings) and all(snap[k] == 0 for k in wings):
            self.calls.say("New nose fitted.", P2, key="nose", expires_s=30)

    def _race_laps_left(self) -> int | None:
        """Full laps after this one, in a race."""
        s = self.state
        if self.mode != "race" or not s.lap or not s.session or not s.session.get("total_laps"):
            return None
        return max(0, s.session["total_laps"] - s.lap["current_lap_num"])

    def _name(self, idx: int) -> str:
        raw = self.state.driver_name(idx)
        return raw.title() if raw.isupper() else raw

    # -- wording -----------------------------------------------------------------
    def describe(self, before: dict[str, Any], now: dict[str, Any]) -> tuple[str, bool, bool]:
        """(what to say, urgent?, push lap gone?) for the change before -> now."""
        def up(k):
            return now[k] - before[k]

        mode = self.mode
        parts: list[str] = []
        urgent = lap_gone = False

        if (now["engine_blown"] and not before["engine_blown"]) or \
                (now["engine_seized"] and not before["engine_seized"]):
            return "Engine's gone. Park it safely, off the racing line.", True, True

        fl, fr = now["front_left_wing_damage"], now["front_right_wing_damage"]
        if up("front_left_wing_damage") > 0 or up("front_right_wing_damage") > 0:
            worst = max(fl, fr)
            if fl and fr:
                side = "both sides"
            else:
                side = "left side" if fl else "right side"
            if worst >= HEAVY_WING_PCT:
                urgent = lap_gone = True
                fix = {"race": "Box this lap, new nose.",
                       "qualifying": "Bring it in, new nose.",
                       }.get(mode, "Box, we'll change the nose.")
                left = self._race_laps_left()
                if left is not None and left < BOX_MIN_LAPS_LEFT:
                    # A stop costs more than limping round (real Las Vegas: wing
                    # gone on lap 12 of 13, P4, Albon 0.9 behind).
                    fix = "Stay out, bring it home." if left else "Bring it home."
                what = "We've lost the front wing." if worst >= 90 else \
                    f"Front wing damage, {side}, {worst} percent."
                parts.append(f"{what} {fix}")
            elif worst >= MINOR_PCT:
                lap_gone = True
                parts.append(f"Front wing damage, {side}, {worst} percent. "
                             "You'll have understeer.")
            else:
                parts.append(f"Bit of front wing damage, {worst} percent. We can live with it.")

        if up("rear_wing_damage") > 0:
            rw = now["rear_wing_damage"]
            if rw >= HEAVY_WING_PCT:
                urgent = lap_gone = True
                parts.append(f"Rear wing damage, {rw} percent. Box, box.")
            else:
                parts.append(f"Rear wing damage, {rw} percent. Rear will be light.")

        aero = [(name, now[k]) for name, k in (("floor", "floor_damage"),
                                               ("diffuser", "diffuser_damage"),
                                               ("sidepod", "sidepod_damage")) if up(k) > 0]
        if aero:
            worst = max(v for _, v in aero)
            names = " and ".join(n for n, _ in aero)
            if worst >= AERO_LOSS_PCT:
                lap_gone = True
                parts.append(f"{names.capitalize()} damage, {worst} percent. "
                             "You'll be down on downforce.")
            else:
                parts.append(f"Some {names} damage, {worst} percent.")

        if up("gearbox_damage") >= MECHANICAL_STEP_PCT:
            urgent = True
            parts.append(f"Gearbox damage, {now['gearbox_damage']} percent. "
                         "Easy on the downshifts.")
        if up("engine_damage") >= MECHANICAL_STEP_PCT:
            urgent = True
            parts.append(f"Engine damage, {now['engine_damage']} percent. Short-shift, look after it.")
        if now["drs_fault"] and not before["drs_fault"]:
            parts.append("DRS fault, it won't open.")
        if now["ers_fault"] and not before["ers_fault"]:
            urgent = True
            parts.append("ERS fault, no deployment.")
        return " ".join(parts), urgent, lap_gone
