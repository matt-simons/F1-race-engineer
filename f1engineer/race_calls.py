"""Race calls: the start, positions, gaps, the finish.

From a real F1 23 race at Bahrain: the car appears on the grid about a second
before the start lights (no formation lap), the lights take 4 s, and the
first lap is chaos: it went P20 to P8, and calling every position change
made eight calls in a minute. A real engineer stays quiet from lights out
through the opening corners, then sums up. So:

  - On the grid, before the lights: a short radio check.
  - Lights out to the end of sector 1 (or 30 s, whichever is later): the
    opening. Nothing but urgent calls; coaching is dropped, not queued.
  - Then one summary: "Great start, up 12, P8."
  - After that, position changes at most every 10 s, with some variety.
  - At the end of each lap: gaps ahead and behind, and whether you're
    catching or being caught; the lap time only when it's a race best, said
    together with "fastest lap" if it is one.
  - Lap 1 (standing start) is never a "personal best" comparison.
  - When you cross the line at the end: result, places gained, fastest lap.
"""

from __future__ import annotations

import itertools
from typing import Any

from . import speech
from .calls import P1, P2, CallManager
from .corners import sector_boundaries
from .state import SessionState

OPENING_MIN_S = 30.0
POSITION_GAP_S = 10.0
FINISHED = 3  # result_status

GAINED = itertools.cycle(["P{p}. Nice move.", "Up to P{p}.", "That's P{p}. Good job.",
                          "P{p} now."])
LOST = itertools.cycle(["Down to P{p}.", "P{p}. Keep your head.", "Lost one, P{p}."])


def _name(raw: str) -> str:
    return raw.title() if raw.isupper() else raw


class RaceCalls:
    def __init__(self, state: SessionState, calls: CallManager):
        self.state = state
        self.calls = calls
        self.reset()

    def reset(self) -> None:
        self.grid: int | None = None
        self.lights_on = 0
        self.lights_out_at: float | None = None
        self.opening = False
        self._opening_done = False
        self._radio_done = False
        self._said_pos: int | None = None
        self._pending_pos: tuple[int, float] | None = None
        self._last_pos_call = -1e9
        self._gaps_prev: dict[str, tuple[str, float]] = {}
        self._fastest_lap_pending = False
        self._finished = False
        self.calls.opening = False

    def _say(self, kind: str, facts: dict, text: str, priority: int, key: str,
             expires_s: float) -> None:
        coach = getattr(self, "coach", None)
        if coach is not None:
            coach.say(kind, facts, text, priority, key=key, expires_s=expires_s)
        else:
            self.calls.say(text, priority, key=key, expires_s=expires_s)

    # -- events ------------------------------------------------------------------
    def on_event(self, e: dict[str, Any]) -> None:
        code = e["code"]
        now = self.calls.clock()
        if code == "STLG":
            self.lights_on = e.get("num_lights", 0)
        elif code == "LGOT":
            self.lights_out_at = now
            self.opening = True
            self.calls.opening = True
            if self.state.lap:
                self.grid = self.state.lap["grid_position"] or self.state.lap["car_position"]
        elif code == "FTLP" and e.get("vehicle_idx") == self.state.player_idx:
            self._fastest_lap_pending = True

    # -- per packet --------------------------------------------------------------
    def update(self) -> None:
        s = self.state
        lap = s.lap
        if not lap or not s.session:
            return
        now = self.calls.clock()
        if not self._radio_done:
            self._grid_radio_check()
        if self.opening:
            self._check_opening_over(now)
            return
        if self._opening_done:
            self._track_position(lap["car_position"], now)
        if not self._finished and lap["result_status"] == FINISHED and self.grid:
            self._finished = True
            self._result()

    def _grid_radio_check(self) -> None:
        s = self.state
        lap = s.lap
        if lap["driver_status"] == 0:
            return
        self._radio_done = True  # once, whether or not there's time to say it
        if self.lights_out_at is not None or self.lights_on >= 3:
            return  # too late: never talk over the lights
        pos = lap["grid_position"] or lap["car_position"]
        self.calls.say(f"Radio check. P{pos} on the grid. Good luck.", P1, key="radio_check",
                       expires_s=4)

    def _check_opening_over(self, now: float) -> None:
        s = self.state
        lap = s.lap
        if now - self.lights_out_at < OPENING_MIN_S:
            return
        bounds = sector_boundaries(s.session["track_id"])
        end = bounds[0] if bounds else (s.session.get("track_length") or 0) / 3
        if lap["current_lap_num"] == 1 and lap["lap_distance"] < end:
            return
        self.opening = False
        self.calls.opening = False
        self._opening_done = True
        pos = lap["car_position"]
        self._said_pos = pos
        self._last_pos_call = now
        moved = (self.grid or pos) - pos
        if moved >= 5:
            text = f"Great start, up {moved}. P{pos}."
        elif moved > 0:
            text = f"Good start, up {moved}. P{pos}."
        elif moved == 0:
            text = f"Held position, P{pos}."
        else:
            text = f"Lost {-moved} at the start. P{pos}. Plenty of time."
        self._say("race_start", {"grid": self.grid, "position": pos, "places_gained": moved},
                  text, P2, key="position", expires_s=20)

    def _track_position(self, pos: int, now: float) -> None:
        if self._said_pos is None:
            self._said_pos = pos
            return
        if pos == self._said_pos:
            self._pending_pos = None
            return
        if not self._pending_pos or self._pending_pos[0] != pos:
            self._pending_pos = (pos, now)
            return
        settled = now - self._pending_pos[1] >= 2.0  # ignore flicker side by side
        if settled and now - self._last_pos_call >= POSITION_GAP_S:
            gained = pos < self._said_pos
            self._said_pos = pos
            self._pending_pos = None
            self._last_pos_call = now
            text = (next(GAINED) if gained else next(LOST)).format(p=pos)
            self.calls.say(text, P2, key="position", expires_s=15)

    # -- end of a lap --------------------------------------------------------------
    def lap_complete(self, lap) -> None:
        """Race replacement for the plain lap-time call."""
        if not lap.lap_time_ms or self._finished:
            return
        s = self.state
        lost = self.calls.lost_laps
        earlier = [l for n, l in s.laps.items()
                   if l is not lap and n != 1 and l.lap_time_ms and not l.invalid
                   and n not in lost]
        best_before = min((l.lap_time_ms for l in earlier), default=None)
        parts = []
        if lap.lap_num != 1 and not lap.invalid and (best_before is None
                                                     or lap.lap_time_ms < best_before):
            t = speech.lap_time(lap.lap_time_ms)
            if self._fastest_lap_pending:
                parts.append(f"{t}. That's the fastest lap of the race.")
            elif best_before is not None:
                parts.append(f"{t}, your best yet, "
                             f"{speech.delta((best_before - lap.lap_time_ms) / 1000)} quicker.")
            else:
                parts.append(f"{t}.")
        self._fastest_lap_pending = False
        gaps = self.gaps_text()
        if gaps:
            parts.append(gaps)
        if parts:
            self._say("race_lap", {"lap": lap.lap_num, "lap_time_ms": lap.lap_time_ms,
                                   "best_before_ms": best_before,
                                   "gaps": self._gaps_prev}, " ".join(parts), P2,
                      key="lap_time", expires_s=30)

    def gaps_text(self) -> str:
        """'Russell 1.2 ahead, you're catching, three tenths a lap. Gap behind 2.4.'"""
        s = self.state
        lap, cars = s.lap, s.all_laps
        if not lap or not cars:
            return ""
        pos = lap["car_position"]
        out = []
        ahead_ms = lap["delta_to_car_in_front_ms"]
        if pos > 1 and ahead_ms:
            ahead_idx = next((i for i, c in enumerate(cars) if c["car_position"] == pos - 1), None)
            who = _name(s.driver_name(ahead_idx)) if ahead_idx is not None else "Car ahead"
            gap = ahead_ms / 1000
            text = f"{who} {gap:.1f} ahead"
            trend = self._trend("ahead", who, gap)
            if gap < 1.0:
                text += ", DRS range"
            elif trend is not None and trend > 0.1:
                text += f", you're catching, {speech.delta(trend)} a lap"
            elif trend is not None and trend < -0.1:
                text += f", pulling away, {speech.delta(-trend)} a lap"
            out.append(text + ".")
        behind = next((c for c in cars if c["car_position"] == pos + 1 and c["result_status"] == 2),
                      None)
        if behind and behind["delta_to_car_in_front_ms"]:
            gap = behind["delta_to_car_in_front_ms"] / 1000
            text = f"Gap behind {gap:.1f}"
            behind_idx = cars.index(behind)
            trend = self._trend("behind", s.driver_name(behind_idx), gap)
            if trend is not None and trend > 0.1:
                text += f", closing, {speech.delta(trend)} a lap"
            out.append(text + ".")
        return " ".join(out)

    def _trend(self, side: str, who: str, gap: float) -> float | None:
        """How much the gap to the same car shrank since last lap (positive =
        closing). None if it's a different car from last lap."""
        prev = self._gaps_prev.get(side)
        self._gaps_prev[side] = (who, gap)
        if prev is None or prev[0] != who:
            return None
        return prev[1] - gap

    def _result(self) -> None:
        s = self.state
        pos = s.lap["car_position"]
        gained = self.grid - pos
        if pos == 1:
            text = "That's the win! P1. Brilliant drive."
        elif pos <= 3:
            text = f"P{pos}, that's a podium!"
        else:
            text = f"Chequered flag. P{pos}."
        if gained >= 3:
            text += f" Up {gained} from P{self.grid} on the grid."
        best = min((l.lap_time_ms for n, l in s.laps.items() if l.lap_time_ms and n != 1),
                   default=None)
        fastest = self._race_fastest_lap_is_mine()
        if fastest:
            text += " And the fastest lap."
        elif best:
            text += f" Best lap {speech.lap_time(best)}."
        if pos > 1:
            text += " Great job, bring it home."
        self._say("race_result", {"position": pos, "grid": self.grid,
                                  "fastest_lap": fastest, "best_lap_ms": best},
                  text, P1, key="result", expires_s=60)

    def _race_fastest_lap_is_mine(self) -> bool:
        s = self.state
        me = s.player_idx
        bests = {}
        for idx, h in s.histories.items():
            n = h["best_lap_time_lap_num"]
            if n and n <= len(h["laps"]) and h["laps"][n - 1]["lap_time_ms"]:
                bests[idx] = h["laps"][n - 1]["lap_time_ms"]
        return bool(bests) and min(bests, key=bests.get) == me
