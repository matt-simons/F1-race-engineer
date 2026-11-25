"""What the engineer says about timing and the session, like a real pit wall.

Practice and qualifying:
  - lap time with your timesheet position and gap, straight after the line
  - when rivals improve and push you down the order
  - in-lap debrief: position, fastest sectors, where the time is going
  - session time left, and how many runs that leaves
  - out-lap: tyre temperature and traffic before you start the push lap
  - warning when a car on a push lap is closing on you on your out- or in-lap
Qualifying only:
  - silence on a push lap, until the lap is lost (deleted, or more than a
    second down on your best), then "that lap's gone"
  - chequered flag: last lap or bring it in
"""

from __future__ import annotations

from typing import Any

from . import speech
from .calls import P1, P2, CallManager
from .corners import corner_at
from .state import SessionState
from .timing import (DRIVER_FLYING, DRIVER_GARAGE, DRIVER_IN_LAP, DRIVER_OUT_LAP,
                     LiveDelta, Timesheet, traffic)

LOST_LAP_S = 1.0          # this far down on your best and the push lap is gone
LOST_LAP_MIN_FRAC = 0.1   # ...but only once you're this far round the lap
LOST_VS_LEADER_S = 3.0    # no lap of your own yet: this far off the leader's pace
ABORT_LIFT_S = 1.0        # lifting this long where your best lap was flat = backing off
TIME_MARKERS = (600, 300, 120)
RIVAL_CALL_GAP_S = 30.0   # at most one "X goes P1" call this often
PUSH_BEHIND_S = 2.5
GAP_WANTED_S = 5.0        # space you want to the car ahead when starting a push lap       # car on a push lap this close behind you: get out of the way
CARCASS_READY_C = 90      # F1 23 carcass temps: ~70 out of the garage, ~100 on a push lap
CARCASS_NEARLY_C = 85
SECTOR_NAMES = ("one", "two", "three")


def _name(raw: str) -> str:
    return raw.title() if raw.isupper() else raw


def _minutes(seconds: float) -> str:
    m = int(seconds // 60)
    return "one minute" if m == 1 else f"{m} minutes"


class TimingCalls:
    def __init__(self, state: SessionState, calls: CallManager):
        self.state = state
        self.calls = calls
        self.sheet = Timesheet(state)
        self.delta = LiveDelta(state)
        self.delta.excluded = calls.lost_laps  # spun or aborted laps aren't a fair reference
        self.rules = None  # the engineer's RulesEngine: lock-ups etc. for the debrief
        self.coach = None  # the engineer's Coach: phrases the debrief
        self.reset()

    def reset(self) -> None:
        self._status: int | None = None
        self._time_left: int | None = None
        self._said_markers: set[int] = set()
        self._flag_called = False
        self._prep_called_at: float | None = None
        self._my_pos: int | None = None
        self._ahead_of_me: set[int] = set()
        self._rival_pending: tuple[str, int] | None = None  # (who improved, their position)
        self._last_rival_call = -1e9
        self._next_sheet_check = 0.0
        self._lift_since: float | None = None
        self._run_laps: set[int] = set()  # push laps since leaving the garage
        # Time lost per corner on the current push lap: lap -> {corner: seconds}
        self._corner_loss: dict[int, dict[str, float]] = {}
        self._corner_now: tuple[int, str, float] | None = None  # (lap, corner, delta at entry)
        self.calls.lost_laps.clear()

    # -- helpers -----------------------------------------------------------
    @property
    def mode(self) -> str:
        return self.calls.mode

    def _timed_session(self) -> bool:
        s = self.state.session
        return bool(s) and self.mode in ("practice", "qualifying") \
            and s["session_type_name"] not in ("time_trial", "one_shot_qualifying")

    def _ref_lap_s(self) -> float:
        best = self.state.best_lap()
        return best.lap_time_ms / 1000 if best and best.lap_time_ms else 90.0

    def runs_left(self, time_left: float) -> int:
        """Out-lap + push lap + in-lap, plus a turnaround in the garage."""
        return int(time_left // (3 * self._ref_lap_s() + 45))

    # -- called from the engineer --------------------------------------------
    def radio_check_extra(self) -> str:
        s = self.state.session
        if self._timed_session() and s["session_time_left"] > 60:
            return f" {_minutes(s['session_time_left']).capitalize()} left."
        return ""

    def lap_time_suffix(self, lap_ms: int, invalid: bool, lost: bool = False) -> str:
        """' P2, a tenth off.' for the lap-time call, when there's a timesheet."""
        if invalid or lost or not self._timed_session() or not self.sheet.has_rivals():
            return ""
        me = self.state.player_idx
        pos = self.sheet.position_for(lap_ms)
        mine = self.sheet.mine()
        if mine and mine.best_ms < lap_ms:
            return ""  # not an improvement: the timesheet hasn't changed
        others = [e for e in self.sheet.entries() if e.car_idx != me]
        if not others:
            return ""
        if pos == 1:
            return f" That's P1, {speech.delta((others[0].best_ms - lap_ms) / 1000)} clear."
        word = " provisionally" if self.mode == "qualifying" else ""
        return f" P{pos}{word}, {speech.delta((lap_ms - others[0].best_ms) / 1000)} off."

    def status_extra(self) -> list[str]:
        out = []
        if self._timed_session() and self.sheet.has_rivals():
            mine = self.sheet.mine()
            entries = self.sheet.entries()
            if mine:
                pos = entries.index(mine) + 1
                if pos == 1 and len(entries) > 1:
                    out.append(f"P1, {speech.delta((entries[1].best_ms - mine.best_ms) / 1000)} clear.")
                elif pos > 1:
                    out.append(f"P{pos}, {speech.delta((mine.best_ms - entries[0].best_ms) / 1000)} off.")
        if self._timed_session():
            out.append(f"{_minutes(self.state.session['session_time_left']).capitalize()} left.")
        return out

    def update(self) -> None:
        s = self.state
        if not s.lap or not s.session or not self._timed_session():
            return
        now = self.calls.clock()
        status = s.lap["driver_status"]
        prev, self._status = self._status, status
        if prev is not None and status != prev:
            self._status_change(prev, status)
        if status == DRIVER_FLYING:
            self._run_laps.add(s.lap["current_lap_num"])
        if self.mode == "qualifying":
            self._check_lost_lap()
            self._check_flag()
        self._check_time_markers()
        if status == DRIVER_OUT_LAP:
            self._out_lap_prep(now)
        if status in (DRIVER_OUT_LAP, DRIVER_IN_LAP):
            self._check_car_behind()
        if now >= self._next_sheet_check:
            self._next_sheet_check = now + 1.0
            self._check_rivals(now)

    # -- status changes ----------------------------------------------------
    def _status_change(self, prev: int, status: int) -> None:
        if status == DRIVER_IN_LAP and prev == DRIVER_FLYING:
            text = self.debrief()
            if text:
                facts = {"timesheet_and_mistakes": text}
                analyst_facts = getattr(self, "analyst_facts", None)
                if analyst_facts:
                    facts["last_lap_vs_best"] = analyst_facts()
                if self.coach:
                    self.coach.say("qualifying_debrief", facts, text, P2, key="debrief",
                                   expires_s=90)
                else:
                    self.calls.say(text, P2, key="debrief", expires_s=90)
        elif status == DRIVER_GARAGE and prev in (DRIVER_IN_LAP, DRIVER_FLYING, DRIVER_OUT_LAP):
            left = self.state.session["session_time_left"]
            # This says the time left, so skip a "10 minutes left" marker just after it.
            self._said_markers.update(m for m in TIME_MARKERS if left - 60 <= m <= left)
            if left > 60:
                runs = self.runs_left(left)
                if runs == 0:
                    tail = "Not enough for another run."
                elif runs == 1:
                    tail = "Time for one more run."
                else:
                    tail = f"Time for {runs} more runs."
                self.calls.say(f"{_minutes(left).capitalize()} left. {tail}", P2,
                               key="garage", expires_s=60)
        elif status == DRIVER_OUT_LAP:
            self._prep_called_at = None
            self._run_laps = set()

    # -- qualifying: a push lap that's gone opens the radio ------------------
    def _check_lost_lap(self) -> None:
        lap = self.state.lap
        n = lap["current_lap_num"]
        if lap["driver_status"] != DRIVER_FLYING or n in self.calls.lost_laps:
            return
        if lap["current_lap_invalid"]:
            self.calls.lost_laps.add(n)  # the track-limits call says it
            return
        track = self.state.session.get("track_length") or 0
        if not track or lap["lap_distance"] < 0:
            return
        if self._backing_off():
            self.calls.lost_laps.add(n)  # your call, nothing to say
            return
        self._track_corner_loss(n, lap["lap_distance"])
        if lap["lap_distance"] < LOST_LAP_MIN_FRAC * track:
            return
        d = self.delta.seconds()
        if d is None:
            # First push lap: no lap of your own to compare with. Catch the
            # big ones (an off, a slow moment) against the leader's sector
            # times, at each sector boundary. Spins are caught directly.
            d = self._behind_leader_at_sector()
            if d is None or d <= LOST_VS_LEADER_S:
                return
        if d > LOST_LAP_S:
            self.calls.lost_laps.add(n)
            left = self.state.session["session_time_left"]
            # Going again needs a cool-down lap and another push lap.
            tail = "Cool the tyres, we'll go again." if left > 2 * self._ref_lap_s() \
                else "Bring it in."
            where = self._worst_corner(n)
            through = f" in {where}" if where else ""
            self.calls.say(f"That lap's gone, {speech.delta(d)} down{through}. {tail}", P2,
                           key="lap_lost", expires_s=30)

    def _track_corner_loss(self, lap_num: int, dist: float) -> None:
        """Delta gained through each corner, so a lost lap can say where it went
        (the delta crosses the threshold after the mistake, not at it)."""
        d = self.delta.seconds()
        if d is None:
            return
        name = corner_at(self.state.session["track_id"], dist)
        if name and name.startswith("the exit of "):
            name = name[len("the exit of "):]  # the exit's part of the corner
        cur = self._corner_now
        if cur and (cur[0] != lap_num or cur[1] != name):
            if cur[0] == lap_num and cur[1]:
                losses = self._corner_loss.setdefault(lap_num, {})
                losses[cur[1]] = losses.get(cur[1], 0.0) + d - cur[2]
            cur = None
        if cur is None:
            self._corner_now = (lap_num, name, d)

    def _worst_corner(self, lap_num: int) -> str | None:
        losses = dict(self._corner_loss.get(lap_num, {}))
        cur = self._corner_now
        d = self.delta.seconds()
        if cur and cur[0] == lap_num and cur[1] and d is not None:
            losses[cur[1]] = losses.get(cur[1], 0.0) + d - cur[2]  # corner you're in now
        if not losses:
            return None
        name, lost = max(losses.items(), key=lambda kv: kv[1])
        return name if lost >= 0.3 else None

    def _behind_leader_at_sector(self) -> float | None:
        lap = self.state.lap
        leader = self.sheet.leader()
        if leader is None or lap["sector"] == 0:
            return None
        mine = lap["sector1_time_ms"]
        theirs = leader.sectors[0]
        if lap["sector"] == 2:
            mine += lap["sector2_time_ms"]
            theirs += leader.sectors[1]
        return (mine - theirs) / 1000 if mine else None

    def _backing_off(self) -> bool:
        """Off the throttle (and brake) for a while at a point where your best
        lap was flat out: you've abandoned the lap on purpose."""
        t = self.state.telemetry
        ref = self.delta.ref_sample_at(self.state.lap["lap_distance"])
        now = self.calls.clock()
        if t and ref and ref.throttle > 0.9 and t["throttle"] < 0.1 and t["brake"] < 0.05 \
                and t["speed_kph"] > 120:
            if self._lift_since is None:
                self._lift_since = now
            return now - self._lift_since >= ABORT_LIFT_S
        self._lift_since = None
        return False

    def _check_flag(self) -> None:
        left = self.state.session["session_time_left"]
        if self._flag_called or left > 0 or self._time_left is None:
            return
        self._flag_called = True
        status = self.state.lap["driver_status"]
        if status == DRIVER_FLYING and self.calls.on_push_lap():
            self.calls.say("Chequered flag's out. This is the last lap, make it count.", P2,
                           key="flag", expires_s=20, push_ok=True)
        elif status == DRIVER_OUT_LAP:
            self.calls.say("Chequered flag. We won't make it round in time. Bring it in.",
                           P2, key="flag", expires_s=30)

    def _check_time_markers(self) -> None:
        s = self.state.session
        left = s["session_time_left"]
        prev, self._time_left = self._time_left, left
        if prev is None or s.get("game_paused"):
            return
        for mark in TIME_MARKERS:
            if prev > mark >= left and mark not in self._said_markers \
                    and s["session_duration"] > mark + 60:
                self._said_markers.add(mark)
                self.calls.say(f"{_minutes(mark).capitalize()} left in the session.", P2,
                               key="time_left", expires_s=60)

    # -- out-lap -------------------------------------------------------------
    def _out_lap_prep(self, now: float) -> None:
        """Once per out-lap, at the start of the final sector."""
        s = self.state
        if self._prep_called_at is not None or s.lap["sector"] != 2 or not s.telemetry:
            return
        self._prep_called_at = now
        inner = s.telemetry["tyres_inner_temperature"]  # RL, RR, FL, FR
        rears, fronts = (inner[0] + inner[1]) / 2, (inner[2] + inner[3]) / 2
        coolest = min(rears, fronts)
        avg = round((rears + fronts) / 2)
        if coolest >= CARCASS_READY_C:
            parts = ["Tyres are in the window."]
        elif coolest >= CARCASS_NEARLY_C:
            parts = [f"Tyres nearly there, {avg} degrees. Lean on them through the last sector."]
        else:
            parts = [f"Tyres still cool, {avg} degrees. Work them hard through the last sector."]
        if coolest < CARCASS_READY_C and abs(fronts - rears) >= 6:
            parts.append("Fronts are the cold ones." if fronts < rears else "Rears are the cold ones.")
        ahead, _ = traffic(s, max_s=12.0)
        if ahead is None:
            parts.append("Clear track ahead.")
        else:
            gap = round(ahead.gap_s)
            what = {DRIVER_FLYING: "on a push lap", DRIVER_OUT_LAP: "on an out-lap",
                    DRIVER_IN_LAP: "on an in-lap"}.get(ahead.driver_status, "")
            sec = "second" if gap == 1 else "seconds"
            if ahead.gap_s < GAP_WANTED_S and ahead.driver_status != DRIVER_FLYING:
                parts.append(f"Car ahead {gap} {sec}, {what}. Back off, make a gap before the line.")
            else:
                parts.append(f"Car ahead {gap} {sec}{', ' + what if what else ''}.")
        self.calls.say(" ".join(parts), P2, key="out_lap_prep", expires_s=25)

    def _check_car_behind(self) -> None:
        _, behind = traffic(self.state, max_s=PUSH_BEHIND_S)
        if behind and behind.driver_status == DRIVER_FLYING:
            gap = max(1, round(behind.gap_s))
            sec = "second" if gap == 1 else "seconds"
            self.calls.say(f"Car behind on a push lap, {gap} {sec}. Let it through.", P1,
                           key=f"behind_{behind.car_idx}", cooldown_s=60)

    # -- timesheet -----------------------------------------------------------
    def _check_rivals(self, now: float) -> None:
        if not self.sheet.has_rivals():
            return
        entries = self.sheet.entries()
        me = self.state.player_idx
        idx = next((i for i, e in enumerate(entries) if e.car_idx == me), None)
        if idx is None:
            return
        pos = idx + 1
        ahead = {e.car_idx for e in entries[:idx]}
        if self._my_pos is not None and pos < self._my_pos:
            # You've improved: anything queued about where you were is stale.
            self._rival_pending = None
            self.calls.cancel("timesheet")
        if self._my_pos is not None and pos > self._my_pos:
            new = [e for e in entries[:idx] if e.car_idx not in self._ahead_of_me]
            if new:
                who = new[-1]
                self._rival_pending = (_name(who.name), entries.index(who) + 1)
        self._my_pos, self._ahead_of_me = pos, ahead
        if self._rival_pending and now - self._last_rival_call >= RIVAL_CALL_GAP_S:
            who, their_pos = self._rival_pending
            self._rival_pending = None
            self._last_rival_call = now
            gap = (entries[idx].best_ms - entries[0].best_ms) / 1000
            verb = f"goes P{their_pos}" if their_pos <= 3 else "improves"
            self.calls.say(f"{who} {verb}. You're P{pos}, {speech.delta(gap)} off.", P2,
                           key="timesheet", expires_s=90)

    def debrief(self) -> str | None:
        """Position, then where the time is: fastest sectors and biggest loss,
        then lock-ups and wheelspin on this run's push laps."""
        text = self._timesheet_debrief()
        mistakes = self.rules.summary(self.rules.on_laps(self._run_laps)) if self.rules else ""
        if text and mistakes:
            return f"{text} {mistakes}"
        return text or (mistakes or None)

    def _timesheet_debrief(self) -> str | None:
        if not self.sheet.has_rivals():
            return None
        entries = self.sheet.entries()
        me = self.state.player_idx
        mine = next((e for e in entries if e.car_idx == me), None)
        if mine is None:
            return None
        pos = entries.index(mine) + 1
        parts = []
        best = self.sheet.best_sectors()
        purple = [i for i in range(3) if best[i] and best[i][1] == me]
        if pos == 1:
            if len(entries) > 1:
                parts.append(f"P1, {speech.delta((entries[1].best_ms - mine.best_ms) / 1000)} clear.")
            else:
                parts.append("P1.")
            if purple:
                parts.append(self._purple_text(purple))
            return " ".join(parts)
        leader = entries[0]
        lname = _name(leader.name)
        parts.append(f"P{pos}, {speech.delta((mine.best_ms - leader.best_ms) / 1000)} off {lname}.")
        if purple:
            parts.append(self._purple_text(purple))
        diffs = [(mine.sectors[i] - leader.sectors[i]) / 1000 for i in range(3)]
        worst = max(range(3), key=lambda i: diffs[i])
        if diffs[worst] > 0.05:
            parts.append(f"Sector {SECTOR_NAMES[worst]} is where it's going, "
                         f"{speech.delta(diffs[worst])} off {lname}.")
        for i in range(3):
            if i == worst or i in purple:
                continue
            if diffs[i] > 0.05:
                parts.append(f"Sector {SECTOR_NAMES[i]}, {speech.delta(diffs[i])} off.")
            elif diffs[i] < -0.05:
                parts.append(f"Sector {SECTOR_NAMES[i]}, {speech.delta(diffs[i])} up on {lname}.")
        return " ".join(parts)

    @staticmethod
    def _purple_text(sectors: list[int]) -> str:
        if len(sectors) == 1:
            return f"Fastest sector {SECTOR_NAMES[sectors[0]]} of anyone."
        names = " and ".join(SECTOR_NAMES[i] for i in sectors)
        return f"Fastest in sectors {names}."
