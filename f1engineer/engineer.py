"""The race engineer: watches the session and queues calls.

Covers the basics a real engineer says every session: radio check, lap times
against your best, track-limit deletions, position changes, flags, penalties,
and answers to the controller buttons. Timing and session calls (timesheet,
debriefs, out-lap prep, time left) live in timing_calls.py. The rules engine
(lock-ups, temps, wear) and Haiku coaching plug in here later. Impacts and damage live in
damage_calls.py.
"""

from __future__ import annotations

from typing import Any

from . import speech
from .calls import P0, P1, P2, P3, CallManager
from .state import SessionState
from .coach import Coach
from .damage_calls import DamageCalls
from .lapcompare import LapAnalyst
from .race_calls import RaceCalls
from .rules import RulesEngine
from .timing import body_slip_deg, traffic
from .timing_calls import TimingCalls

# Phrases rendered at start-up so they play with no delay.
PRERENDER = [
    "Safety car, safety car. No overtaking.",
    "Virtual safety car. Watch your delta.",
    "Green flag, green flag. Back to racing.",
    "Red flag, red flag. Session stopped.",
    "Track limits, that lap's deleted.",
    "Nothing to repeat yet.",
    "DRS enabled.",
]

ASSISTS_SETTLE_S = 5.0
# Holding a button, or scrolling a menu with a button that's also bound to a
# UDP action, sends a burst of presses. Only the first one counts.
BUTTON_DEBOUNCE_S = 1.0
SPIN_DEG = 60.0           # body slip past this at speed = spun (normal driving < 20)
SPIN_SETTLED_DEG = 30.0   # ...and it's over once back under this, or stopped
REJOIN_WATCH_S = 15.0     # after a spin, warn about cars coming for this long
REJOIN_GAP_S = 3.5

# Infringement types that are track limits (corner cutting / running wide).
TRACK_LIMIT_INFRINGEMENTS = {7, 25, 26, 27, 28, 29}
ORDINALS = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}

PENALTY_TYPES = {0: "Drive-through penalty", 1: "Stop-go penalty", 2: "Grid penalty",
                 5: "That's a warning", 6: "We've been disqualified",
                 17: "That's a black and white flag. Careful"}
# Why, as an engineer says it. {who} is the other car. From the F1 23 UDP
# spec; real Las Vegas race: two stop-gos for collisions, a warning each for
# contact with Sainz and Stroll, 3 s for too many warnings.
INFRINGEMENTS = {
    3: "for the collision with {who}", 4: "for contact with {who}",
    5: "for not giving the place back to {who}", 6: "for not giving the places back",
    7: "for gaining time off track", 8: "for passing {who} off track",
    9: "for passing off track", 11: "for ignoring blue flags", 12: "for ignoring yellow flags",
    17: "for speeding in the pit lane", 21: "for too many warnings",
    34: "for a jump start", 35: "for hitting the safety car",
    36: "for overtaking under the safety car", 37: "for going too fast under the safety car",
    38: "for going too fast under the VSC", 43: "for falling too far behind the safety car",
}
SERVE = {0: " Box to serve it.", 1: " Box to serve it."}


class Engineer:
    def __init__(self, state: SessionState, calls: CallManager,
                 repeat_button: str = "UDP_ACTION_1", status_button: str = "UDP_ACTION_2",
                 coach: Coach | None = None):
        self.state = state
        self.calls = calls
        self.repeat_button = repeat_button
        self.status_button = status_button
        self._buttons_held = 0
        self._radio_check_done = False
        self._assists: tuple | None = None
        self._assists_since = 0.0
        self._safety_car = 0
        self._invalid_called_lap: int | None = None
        self._last_press: dict[str, float] = {}
        self._spinning = False
        self._spin_at = -1e9
        self._track_limit_warnings = 0
        self.timing = TimingCalls(state, calls)
        self.damage = DamageCalls(state, calls)
        self.rules = RulesEngine(state, calls)
        self.race = RaceCalls(state, calls)
        self.analyst = LapAnalyst(state, calls, self.rules)
        # No coach given: rule-based phrasing only (tests, replays, offline).
        self.coach = coach or Coach(calls, enabled=False)
        self.coach.context = self.context
        self.timing.coach = self.race.coach = self.rules.coach = self.coach
        self.timing.analyst_facts = lambda: {k: v for k, v in (self.analyst.last_facts or {}).items()
                                             if not k.startswith("_")} or None
        self.timing.rules = self.rules
        state.subscribe(self._on_state_event)

    # -- hooks from the state --------------------------------------------
    def _on_state_event(self, kind: str, payload: dict[str, Any]) -> None:
        if kind == "session_start":
            self._radio_check_done = False
            self._assists = None
            self._safety_car = 0
            self._invalid_called_lap = None
            self._buttons_held = 0
            self._spinning = False
            self._spin_at = -1e9
            self._track_limit_warnings = 0
            self.calls.dirty_laps.clear()
            self.calls.muted = False
            self.timing.reset()
            self.damage.reset()
            self.rules.reset()
            self.race.reset()
        elif kind == "lap_complete":
            self._lap_complete(payload["lap"])
            self.rules.lap_complete(payload["lap"].lap_num)
            self._lap_coaching(payload["lap"])
        elif kind == "button":
            self._button(payload["button_status"])
        elif kind == "event":
            self._event(payload)

    def update(self) -> None:
        """Call after every packet: checks things that change gradually."""
        s = self.state
        race = self.calls.mode == "race"
        if race:
            self.race.update()  # its own radio check on the grid
        elif not self._radio_check_done and s.session and s.status:
            # The game applies your assists a few seconds after the session
            # starts, so wait until you're moving and they've settled.
            now = self.calls.clock()
            assists = (s.status["traction_control"], s.status["anti_lock_brakes"])
            moving = bool(s.telemetry) and s.telemetry["speed_kph"] > 5
            if not moving or assists != self._assists:
                self._assists, self._assists_since = assists, now
            elif now - self._assists_since >= ASSISTS_SETTLE_S:
                self._radio_check()
        if s.session:
            sc = s.session["safety_car_status"]
            if sc != self._safety_car:
                self._safety_car_change(self._safety_car, sc)
                self._safety_car = sc
        if s.lap:
            lap = s.lap
            n = lap["current_lap_num"]
            # Not a lap to learn from. Pit laps only in a race: in practice and
            # qualifying the out-lap shares its number with the first flying lap.
            if self._safety_car in (1, 2) or (race and lap["pit_status"] != 0):
                self.calls.dirty_laps.add(n)
            if lap["current_lap_invalid"] and self._invalid_called_lap != n \
                    and lap["driver_status"] in (1, 4):
                self._invalid_called_lap = n
                self.calls.say("Track limits, that lap's deleted.", P2, key="invalid")
            self._check_spin()
        self.timing.update()
        self.damage.update()
        self.rules.update()

    def _check_spin(self) -> None:
        s = self.state
        lap, t = s.lap, s.telemetry
        if not t or lap["driver_status"] == 0 or lap["pit_status"] != 0:
            return
        now = self.calls.clock()
        slip = body_slip_deg(s)
        if not self._spinning:
            if slip is not None and slip > SPIN_DEG and t["speed_kph"] > 30 \
                    and now - self._spin_at > REJOIN_WATCH_S:
                self._spinning = True
                self._spin_at = now
                self.calls.dirty_laps.add(lap["current_lap_num"])
                if lap["driver_status"] == 1:
                    self.calls.lost_laps.add(lap["current_lap_num"])
        elif slip is None or slip < SPIN_SETTLED_DEG or t["speed_kph"] < 5:
            # Talk once it's over, not mid-spin.
            self._spinning = False
            lost = self.calls.mode == "qualifying" and lap["driver_status"] == 1
            cause = self._spin_cause()
            self.calls.say("You OK? " + cause + ("That lap's gone. " if lost else "")
                           + "Careful rejoining.", P1, key="spin")
        if now - self._spin_at < REJOIN_WATCH_S and not self._spinning:
            _, behind = traffic(s, max_s=REJOIN_GAP_S)
            if behind:
                gap = max(1, round(behind.gap_s))
                sec = "second" if gap == 1 else "seconds"
                self.calls.say(f"Car coming, {gap} {sec}. Stay off the racing line.", P1,
                               key="rejoin", cooldown_s=REJOIN_WATCH_S)

    def _lap_coaching(self, lap) -> None:
        """Where the lap was won or lost against your reference, and why."""
        if self.calls.mode == "race":
            return  # merged into the race lap-end call
        facts = self.analyst.analyse(lap)
        if not facts or self.calls.mode == "qualifying":
            return
        line = self.analyst.fallback_line(facts)
        if line or self.coach.on:
            sent = {k: v for k, v in facts.items() if not k.startswith("_")}
            sent["incidents_this_lap"] = self.rules.summary(self.rules.on_laps({lap.lap_num}))
            self.coach.say("lap_coaching", sent, line, P3, key="lap_coach", expires_s=40)

    def context(self) -> dict[str, Any]:
        """Session context sent with every coach request."""
        s = self.state
        out: dict[str, Any] = {}
        if s.session:
            out["track"] = s.session["track_name"]
            out["session"] = s.session["session_type_name"]
        if s.lap:
            out["lap"] = s.lap["current_lap_num"]
            if self.calls.mode == "race":
                out["position"] = s.lap["car_position"]
                out["total_laps"] = (s.session or {}).get("total_laps")
            if self._safety_car in (1, 2):
                out["safety_car"] = "virtual" if self._safety_car == 2 else "full: no overtaking, no pushing"
        if s.status:
            out["assists"] = {"traction_control": s.status["traction_control_name"],
                              "abs": bool(s.status["anti_lock_brakes"])}
            out["tyres"] = {"compound": s.status["tyre_compound_name"],
                            "age_laps": s.status["tyres_age_laps"]}
            if s.damage:
                out["tyres"]["wear_pct"] = round(sum(s.damage["tyres_wear"]) / 4)
        return out

    def _spin_cause(self) -> str:
        """What started it: wheelspin or a lock-up just before the car went."""
        before = self.rules.recent(self._spin_at - 2.0, self._spin_at + 0.3)
        if not before:
            return ""
        first = before[0]
        where = first.corner
        if first.kind == "wheelspin":
            return f"Lost the rear on the throttle{' out of ' + where if where else ''}. "
        return f"Locked up{' into ' + where if where else ''} and lost it. "

    # -- individual calls ------------------------------------------------
    def _radio_check(self) -> None:
        self._radio_check_done = True
        ss, st = self.state.session, self.state.status
        session = speech.SESSION_SPOKEN.get(ss["session_type_name"], "the session")
        tc = st["traction_control_name"]
        abs_ = "on" if st["anti_lock_brakes"] else "off"
        quali = self.calls.mode == "qualifying"
        # One-shot qualifying starts you on the flying lap: no radio check
        # after it (real Las Vegas: "Radio check... Let's go." once the lap was done).
        self.calls.say(f"Radio check. {ss['track_name']}, {session}."
                       f"{self.timing.radio_check_extra()} "
                       f"Traction control {tc}, ABS {abs_}. Let's go.",
                       P2, key="radio_check", expires_s=120,
                       valid=lambda: not (quali and self.calls.on_push_lap()))

    def _lap_complete(self, lap) -> None:
        if self.calls.mode == "race":
            # One lap-end call in a race: time, gaps and the best advice.
            facts = self.analyst.analyse(lap)
            line = self.analyst.fallback_line(facts) if facts else None
            if facts:
                facts = dict(facts)
                facts["incidents_this_lap"] = self.rules.summary(self.rules.on_laps({lap.lap_num}))
            self.race.lap_complete(lap, facts, line)
            return
        if not lap.lap_time_ms:
            return
        # Spun or abandoned laps aren't a fair comparison ("12 seconds quicker").
        lost = self.calls.lost_laps | self.calls.dirty_laps
        others = [l for l in self.state.laps.values()
                  if l is not lap and l.lap_time_ms and not l.invalid and l.lap_num not in lost]
        prev_best = min((l.lap_time_ms for l in others), default=None)
        t = speech.lap_time(lap.lap_time_ms)
        mode = self.calls.mode
        if lap.invalid:
            text = f"{t}, but it's deleted."
        elif prev_best is None:
            text = f"Lap time {t}."
        elif lap.lap_time_ms < prev_best:
            text = f"{t}. Personal best, {speech.delta((prev_best - lap.lap_time_ms) / 1000)} quicker."
        else:
            text = f"{t}. Plus {speech.delta((lap.lap_time_ms - prev_best) / 1000)} to your best."
        if mode == "race" and self.state.lap:
            text += f" {speech.position(self.state.lap['car_position'])}."
        else:
            text += self.timing.lap_time_suffix(lap.lap_time_ms, lap.invalid,
                                                lost=lap.lap_num in lost)
        # In qualifying the lap time may go out on the straight after the line,
        # even if you're straight into another push lap; the debrief covers it
        # if it doesn't find a gap in time.
        self.calls.say(text, P2, key="lap_time", expires_s=20 if mode == "qualifying" else 30,
                       push_ok=mode == "qualifying")

    def _safety_car_change(self, old: int, new: int) -> None:
        if new == 1:
            self.calls.say("Safety car, safety car. No overtaking.", P0, key="sc")
        elif new == 2:
            self.calls.say("Virtual safety car. Watch your delta.", P0, key="sc")
        elif new == 0 and old in (1, 2):
            self.calls.say("Green flag, green flag. Back to racing.", P0, key="sc")
        if self.calls.mode == "race":
            self.race.on_safety_car(new)

    def _event(self, e: dict[str, Any]) -> None:
        self.damage.on_event(e)
        if self.calls.mode == "race":
            self.race.on_event(e)
        code = e["code"]
        me = self.state.player_idx
        if code == "PENA" and e.get("vehicle_idx") == me:
            text = self.penalty_text(e)
            if text:
                self.calls.say(text, P1 if e.get("penalty_type") != 5 else P2, key="penalty")
        elif code == "RDFL":
            self.calls.say("Red flag, red flag. Session stopped.", P0, key="red_flag")
        elif code == "FLBK":
            self._flashback()
        elif code == "SEND":
            # Session over (finished, or retired from practice): whatever's
            # still queued is moot. Real: "11 minutes left, time for 2 more
            # runs" after the car was retired and the session had ended.
            self.calls.flush(keep=("result",))
            self.calls.muted = True
        elif code == "DRSE" and self.calls.mode == "race":
            self.calls.say("DRS enabled.", P2, key="drs")

    def _flashback(self) -> None:
        """The game rewound: queued calls may be about things that never
        happened now (a penalty, damage), and this lap isn't a clean one."""
        self.calls.flush(keep=("status", "repeat", "sc"))
        if self.state.lap:
            self.calls.dirty_laps.add(self.state.lap["current_lap_num"])
        self._spinning = False
        self._spin_at = -1e9
        self.calls.log("[engineer] flashback: queue cleared")
        if self.calls.mode == "race":
            self.race.on_flashback()

    def penalty_text(self, e: dict[str, Any]) -> str | None:
        ptype, inf = e.get("penalty_type"), e.get("infringement_type")
        other = e.get("other_vehicle_idx")
        if ptype == 5 and inf in TRACK_LIMIT_INFRINGEMENTS:
            self._track_limit_warnings += 1
            n = self._track_limit_warnings
            return f"That's your {ORDINALS.get(n, f'number {n}')} track limits warning."
        if ptype == 4 and e.get("time_s") and e["time_s"] != 255:
            text = f"{e['time_s']} second penalty"
        else:
            text = PENALTY_TYPES.get(ptype)
        if not text:
            return None
        reason = INFRINGEMENTS.get(inf)
        if reason and "{who}" in reason:
            n = len(self.state.participants["cars"]) if self.state.participants else 0
            if other is None or other == 255 or other >= n:
                reason = None
            else:
                raw = self.state.driver_name(other)
                reason = reason.format(who=raw.title() if raw.isupper() else raw)
        return f"{text}{', ' + reason if reason else ''}.{SERVE.get(ptype, '')}"

    # -- push-to-talk ------------------------------------------------------
    def _button(self, mask: int) -> None:
        from .packets import BUTTONS
        pressed = mask & ~self._buttons_held  # only react to new presses
        self._buttons_held = mask
        names = {BUTTONS[b] for b in BUTTONS if pressed & b}
        now = self.calls.clock()
        # No session yet means menus; paused means the pause menu.
        paused = not self.state.session or bool(self.state.session.get("game_paused"))
        for action in (self.repeat_button, self.status_button):
            if action in names:
                last = self._last_press.get(action, -1e9)
                self._last_press[action] = now
                if now - last < BUTTON_DEBOUNCE_S:
                    names.discard(action)  # part of a burst: already handled or logged
                elif paused:
                    self.calls.log(f"[button] {action}: ignored, in the menus")
                    names.discard(action)
        if self.repeat_button in names:
            self.calls.log(f"[button] {self.repeat_button}: repeat last call")
            self.calls.repeat_last()
        if self.status_button in names:
            self.calls.log(f"[button] {self.status_button}: status update")
            self.calls.say(self.status_text(), P1, key="status")

    def status_text(self) -> str:
        s = self.state
        parts = []
        mode = self.calls.mode
        if s.lap:
            if mode == "race":
                pos = s.lap["car_position"]
                parts.append(f"{speech.position(pos)}.")
                if pos > 1 and s.lap["delta_to_car_in_front_ms"]:
                    parts.append(f"Gap ahead {speech.gap(s.lap['delta_to_car_in_front_ms'])}.")
            else:
                parts.extend(self.timing.status_extra()[:1] if self.timing.sheet.has_rivals()
                             and self.timing.sheet.mine() else [])
                best = s.best_lap()
                if best:
                    parts.append(f"Best {speech.lap_time(best.lap_time_ms)}.")
        if s.status:
            st = s.status
            compound = speech.COMPOUND_SPOKEN.get(st["tyre_compound_name"], "tyres")
            age = st["tyres_age_laps"]
            tyre = f"{compound[0].upper()}{compound[1:]}, {age} lap{'' if age == 1 else 's'}"
            if s.damage:
                wear = sum(s.damage["tyres_wear"]) / 4
                tyre += f", {wear:.0f} percent worn"
            parts.append(tyre + ".")
            if mode == "race":
                fuel = st["fuel_remaining_laps"]
                parts.append(f"Fuel {'plus' if fuel >= 0 else 'minus'} {abs(fuel):.1f} laps.")
            parts.append(f"Battery {st['ers_store_energy'] / 4e6 * 100:.0f} percent.")
        if mode != "race":
            parts.extend(p for p in self.timing.status_extra() if p.endswith("left."))
        return " ".join(parts) or "No data yet."
