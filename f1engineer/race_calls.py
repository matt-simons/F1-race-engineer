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

Behind the safety car (real Las Vegas race, two safety cars): position
changes aren't moves. Passing a car on track is a "give it back" call, said
at once and dropped if you already have; cars dropping behind because they
pit, and places lost while you're in the pits, aren't called at all ("Lost
one to Stroll" and "Magnussen got by, stay with him" were said while the car
sat in the pit box). Closing fast on the car ahead gets a warning: twice the
queue slowed and the car ran into, or past, Magnussen. No lap comparison or
rival sectors on a safety car lap ("carry more speed through sector one").
"""

from __future__ import annotations

import itertools
from typing import Any

from . import speech
from .calls import P0, P1, P2, CallManager
from .corners import sector_boundaries
from .state import SessionState

OPENING_MIN_S = 30.0
SECTOR_WORTH_S = 0.25   # a rival this much quicker in a sector is worth saying
SECTOR_WORDS = ("one", "two", "three")
ADVICE_DELAY_S = 4.0    # session histories (everyone's sector times) arrive after the line
POSITION_GAP_S = 10.0
FINISHED = 3  # result_status
ACTIVE = 2
SC_PASS_SETTLE_S = 0.8   # under the safety car, a pass is called this quickly
# Closing on the car ahead under the safety car: within this gap, this much
# faster (about 29 km/h), and under 3 s from reaching it, off the brake. The
# real race had that every 25-40 s behind the safety car (the queue bunches
# into every braking zone), so it's said rarely: the point is to leave a gap.
SC_CLOSE_GAP_M = 150
SC_CLOSE_MPS = 8.0
SC_CLOSE_TTC_S = 3.0
SC_CLOSE_COOLDOWN_S = 45.0
SC_CLOSE_MAX = 1          # per lap behind the safety car
SC_CRAWLING_KPH = 60      # passing a car this slow under the safety car is fine

GAINED = itertools.cycle(["P{p}. Nice move.", "Up to P{p}.", "That's P{p}. Good job.",
                          "P{p} now."])
GAINED_PAST = itertools.cycle(["P{p}, past {who}.", "Nice move on {who}. P{p}.",
                               "Got {who}. P{p}.", "That's {who} done. P{p}."])
LOST = itertools.cycle(["Down to P{p}.", "P{p}. Keep your head.", "Lost one, P{p}."])
LOST_TO = itertools.cycle(["{who}'s through, P{p}.", "Lost one to {who}. P{p}.",
                           "P{p}, {who} got by. Stay with him."])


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
        self._gaps_raw: dict[str, tuple[str, float]] = {}
        self._fastest_lap_pending = False
        self._finished = False
        self._advice_due: tuple[float, dict | None, str | None] | None = None
        self._sc = 0
        self._in_pits = False
        self._sc_laps: set[int] = set()
        self._sc_close_calls: dict[int, int] = {}
        self._ahead_of: dict[int, int] = {}   # car idx -> its position when we passed it
        self.calls.opening = False

    # -- safety car / flashback hooks from the engineer ----------------------------
    def on_safety_car(self, status: int) -> None:
        was = self._under_sc()
        self._sc = status
        if was and not self._under_sc():
            self._restart()

    def _restart(self) -> None:
        """Back to racing: where you are now, said once, instead of a
        position call for the places that changed as cars pitted."""
        lap = self.state.lap
        if not lap or not self._opening_done:
            return
        pos = lap["car_position"]
        self._said_pos = pos
        self._pending_pos = None
        self._last_pos_call = self.calls.clock()
        ahead = self._car_at(pos - 1) if pos > 1 else None
        who = f", {_name(self.state.driver_name(ahead))} ahead" if ahead is not None else ""
        self.calls.say(f"P{pos} for the restart{who}.", P2, key="position", expires_s=15,
                       valid=self._position_unchanged())

    def on_flashback(self) -> None:
        self._said_pos = None  # resync quietly: the rewind moved everyone
        self._pending_pos = None
        self._advice_due = None

    def _under_sc(self) -> bool:
        return self._sc in (1, 2)

    def _position_unchanged(self):
        """A check for the call queue: still true only while you hold the
        position you had when the call was made. Real race: "Piastri's 0.05
        behind, defend" was said four seconds after Piastri got past."""
        pos = self.state.lap["car_position"] if self.state.lap else None
        return lambda: bool(self.state.lap) and self.state.lap["car_position"] == pos

    def _say(self, kind: str, facts: dict, text: str, priority: int, key: str,
             expires_s: float, must_say: list | None = None,
             valid=None) -> None:
        coach = getattr(self, "coach", None)
        if coach is not None:
            coach.say(kind, facts, text, priority, key=key, expires_s=expires_s,
                      must_say=must_say, valid=valid)
        else:
            self.calls.say(text, priority, key=key, expires_s=expires_s, valid=valid)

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
        if self._under_sc():
            self._sc_laps.add(lap["current_lap_num"])
        in_pits = lap["pit_status"] != 0
        if self._in_pits and not in_pits and self._opening_done:
            self._pit_exit(lap["car_position"], now)
        self._in_pits = in_pits
        if self._opening_done and not in_pits:
            self._track_position(lap["car_position"], now)
        if self._under_sc() and not in_pits:
            self._check_closing(now)
        if self._advice_due and now >= self._advice_due[0]:
            _, analysis, line = self._advice_due
            self._advice_due = None
            self._advice(analysis, line)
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
        facts = {"grid": self.grid, "position": pos, "places_gained": moved}
        if self._under_sc():
            text += " Safety car's out, so we'll bunch up."
            facts["safety_car"] = "out: no overtaking"
        self._say("race_start", facts, text, P2, key="position", expires_s=20)

    def _pit_exit(self, pos: int, now: float) -> None:
        """One call for the whole stop instead of every car that went by."""
        self._said_pos = pos
        self._pending_pos = None
        self._last_pos_call = now
        ahead = self._car_at(pos - 1) if pos > 1 else None
        who = f", {_name(self.state.driver_name(ahead))} ahead" if ahead is not None else ""
        self.calls.say(f"Out in P{pos}{who}.", P2, key="position", expires_s=15)

    def _sc_pass(self, pos: int) -> None:
        """Gained a place under the safety car. Fine if the car you passed
        has pitted, stopped or retired; otherwise give it back, now."""
        s = self.state
        cars = s.all_laps or []
        other = self._car_at(pos + 1)
        if other is None or cars[other]["pit_status"] != 0:
            return
        t = s.all_telemetry
        if t and t[other]["speed_kph"] < SC_CRAWLING_KPH:
            return  # stopped or crawling (real: Sargeant at 53 km/h, retired 5 s later)
        who = _name(s.driver_name(other))
        me = s.player_idx

        def still_ahead() -> bool:
            c = s.all_laps
            return bool(c) and self._under_sc() and c[me]["car_position"] < c[other]["car_position"] \
                and c[other]["pit_status"] == 0 and c[other]["result_status"] == ACTIVE
        self.calls.say(f"Safety car! Give the place back to {who}.", P0, key="sc_pass",
                       expires_s=10, valid=still_ahead)

    def _check_closing(self, now: float) -> None:
        """Under the safety car the queue concertinas. Warn when you're
        running into the back of it."""
        s = self.state
        cars, tel, lap = s.all_laps, s.all_telemetry, s.lap
        track = s.session.get("track_length") or 0
        if not cars or not tel or not track or tel[s.player_idx]["speed_kph"] < 60 \
                or tel[s.player_idx]["brake"] > 0.2 or self._sc_close_calls.get(lap["current_lap_num"], 0) >= SC_CLOSE_MAX:
            return
        me = s.player_idx
        mine = lap["lap_distance"]
        best = None
        for i, c in enumerate(cars):
            if i == me or c["result_status"] != ACTIVE or c["pit_status"] != 0:
                continue
            gap = (c["lap_distance"] - mine) % track
            if gap < SC_CLOSE_GAP_M and (best is None or gap < best[1]):
                best = (i, gap)
        if best is None:
            return
        i, gap = best
        closing = (tel[me]["speed_kph"] - tel[i]["speed_kph"]) / 3.6
        if closing >= SC_CLOSE_MPS and gap / closing < SC_CLOSE_TTC_S:
            who = _name(s.driver_name(i))
            text = f"Easy, you're closing fast on {who}. Leave a gap, the queue bunches up." \
                if not self._sc_close_calls else f"Watch {who}, he's slowing."
            if self.calls.say(text, P1, key="sc_close", expires_s=3,
                              cooldown_s=SC_CLOSE_COOLDOWN_S):
                n = lap["current_lap_num"]
                self._sc_close_calls[n] = self._sc_close_calls.get(n, 0) + 1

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
        if self._under_sc():
            # Not racing: no "nice move". A pass on track has to be given back.
            if now - self._pending_pos[1] < SC_PASS_SETTLE_S:
                return
            gained = pos < self._said_pos
            self._said_pos = pos
            self._pending_pos = None
            if gained:
                self._sc_pass(pos)
            return
        settled = now - self._pending_pos[1] >= 2.0  # ignore flicker side by side
        if settled and now - self._last_pos_call >= POSITION_GAP_S:
            gained = pos < self._said_pos
            self._said_pos = pos
            self._pending_pos = None
            self._last_pos_call = now
            # The car you passed is now just behind; the one that passed you just ahead.
            other = self._car_at(pos + 1 if gained else pos - 1)
            who = _name(self.state.driver_name(other)) if other is not None else None
            if who:
                text = (next(GAINED_PAST) if gained else next(LOST_TO)).format(p=pos, who=who)
            else:
                text = (next(GAINED) if gained else next(LOST)).format(p=pos)
            self.calls.say(text, P2, key="position", expires_s=15,
                           valid=self._position_unchanged())

    # -- rivals ------------------------------------------------------------------
    def _sectors(self, idx: int, lap_num: int) -> tuple[int, int, int] | None:
        """Sector times of one lap of one car, from its session history."""
        h = self.state.histories.get(idx)
        if not h or lap_num < 1 or lap_num > len(h["laps"]):
            return None
        l = h["laps"][lap_num - 1]
        if l["lap_time_ms"] and l["sector1_ms"] and l["sector2_ms"] and l["sector3_ms"]:
            return l["sector1_ms"], l["sector2_ms"], l["sector3_ms"]
        return None

    def _last_full_lap(self, idx: int) -> int | None:
        h = self.state.histories.get(idx)
        if not h:
            return None
        for n in range(len(h["laps"]), 1, -1):  # never lap 1: the standing start
            if self._sectors(idx, n):
                return n
        return None

    def _car_at(self, pos: int) -> int | None:
        cars = self.state.all_laps or []
        return next((i for i, c in enumerate(cars) if c["car_position"] == pos
                     and c["result_status"] == 2), None)

    def rivals(self) -> dict:
        """Last lap's sectors against the cars either side: positive = they
        were quicker. Real Montreal race: Hamilton 0.6-0.9 s quicker in
        sector 2 every lap, level elsewhere."""
        s = self.state
        n = self._last_full_lap(s.player_idx)
        if n is None or not s.lap:
            return {}
        mine = self._sectors(s.player_idx, n)
        pos = s.lap["car_position"]
        out = {}
        for side, p in (("ahead", pos - 1), ("behind", pos + 1)):
            idx = self._car_at(p) if p >= 1 else None
            theirs = self._sectors(idx, n) if idx is not None else None  # same lap
            if theirs:
                out[side] = {"name": _name(s.driver_name(idx)), "lap": n,
                             "they_are_quicker_by_s": [round((m - t) / 1000, 2)
                                                       for m, t in zip(mine, theirs)]}
        return out

    def rival_line(self, rivals: dict) -> str | None:
        """The rival sector difference worth saying, if any."""
        ahead = rivals.get("ahead")
        if ahead:
            d = ahead["they_are_quicker_by_s"]
            i = max(range(3), key=lambda k: d[k])
            if d[i] >= SECTOR_WORTH_S:
                rest = [d[k] for k in range(3) if k != i]
                tail = " You're matching him elsewhere." if all(abs(x) < 0.15 for x in rest) \
                    else ""
                return (f"{ahead['name']}'s quicker in sector {SECTOR_WORDS[i]}, "
                        f"{speech.delta(d[i])}.{tail}")
        behind = rivals.get("behind")
        lap = self.state.lap
        cars = self.state.all_laps or []
        if behind and lap:
            idx = self._car_at(lap["car_position"] + 1)
            gap = cars[idx]["delta_to_car_in_front_ms"] / 1000 if idx is not None else 9
            d = behind["they_are_quicker_by_s"]
            i = max(range(3), key=lambda k: d[k])
            if gap < 1.5 and d[i] >= SECTOR_WORTH_S:
                return (f"{behind['name']}'s quicker in sector {SECTOR_WORDS[i]}, "
                        f"{speech.delta(d[i])}. That's where to defend.")
        return None

    # -- end of a lap --------------------------------------------------------------
    def lap_complete(self, lap, analysis: dict | None = None,
                     analysis_line: str | None = None) -> None:
        """Race replacement for the plain lap-time call: time if it's notable,
        gaps, and the one piece of advice that matters most this lap."""
        if not lap.lap_time_ms or self._finished:
            return
        s = self.state
        if self._under_sc() or lap.lap_num in self._sc_laps:
            # Behind the safety car: no lap time, gaps or advice. The green
            # flag call says when it's racing again.
            self._advice_due = None
            return
        lost = self.calls.lost_laps | self.calls.dirty_laps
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
        fastest = self._fastest_lap_pending
        self._fastest_lap_pending = False
        must = []
        if fastest:
            must.append("fastest lap of the race")
        gaps = self.gaps_text()
        if gaps:
            parts.append(gaps)
        rivals = self.rivals()
        if lap.lap_num in self.calls.dirty_laps:
            analysis = analysis_line = None  # pit stop or spin: nothing to learn from it
        if parts:
            facts = {"lap": lap.lap_num, "lap_time_ms": lap.lap_time_ms,
                     "best_before_ms": best_before, "fastest_lap_of_race": fastest,
                     "gaps": self._gaps_prev, "sectors_vs_rivals": rivals,
                     "laps_left": max(0, (s.session or {}).get("total_laps", 0) - lap.lap_num)}
            # Lap comparison goes with the advice call only, so the two don't repeat.
            self._say("race_lap", facts, " ".join(parts), P2, key="lap_time",
                      expires_s=25, must_say=must, valid=self._position_unchanged())
        # The advice is its own short call (one long call never finds a
        # straight long enough before the next braking zone), decided a few
        # seconds on, when everyone's sector times for this lap are in.
        self._advice_due = (self.calls.clock() + ADVICE_DELAY_S, analysis, analysis_line)

    def _advice(self, analysis: dict | None, analysis_line: str | None) -> None:
        rivals = self.rivals()
        losses = (analysis or {}).get("biggest_losses") or []
        new_best = bool(analysis and analysis.get("new_best"))
        if analysis_line and not new_best and losses and losses[0]["time_s"] >= 0.25:
            advice = analysis_line  # a mistake this lap, with its cause
        else:
            advice = self.rival_line(rivals) or analysis_line
        if advice:
            facts = {"sectors_vs_rivals": rivals, "gaps": self._gaps_prev}
            if analysis:
                facts["this_lap_vs_your_best"] = {k: v for k, v in analysis.items()
                                                  if not k.startswith("_")}
            self._say("race_advice", facts, advice, P2, key="advice", expires_s=45,
                      valid=self._position_unchanged())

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
                text += f", he's pulling away, {speech.delta(-trend)} a lap"
            out.append(text + ".")
        behind = next((c for c in cars if c["car_position"] == pos + 1 and c["result_status"] == 2),
                      None)
        if behind and behind["delta_to_car_in_front_ms"]:
            gap = behind["delta_to_car_in_front_ms"] / 1000
            text = f"Gap behind {gap:.1f}"
            behind_idx = cars.index(behind)
            trend = self._trend("behind", s.driver_name(behind_idx), gap)
            if trend is not None and trend > 0.1:
                text += f", he's closing, {speech.delta(trend)} a lap"
            out.append(text + ".")
        return " ".join(out)

    def _trend(self, side: str, who: str, gap: float) -> float | None:
        """How much the gap to the same car shrank since last lap (positive =
        closing). None if it's a different car from last lap."""
        prev = self._gaps_raw.get(side)
        self._gaps_raw[side] = (who, gap)
        self._gaps_prev[side] = (who, round(gap, 1))  # for the coach, as said: "2.4", not 2.367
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
