"""Timing: the timesheet, live delta to your reference lap, and traffic.

Everything here is worked out from data the game already sends:
  - session history (one packet per car) gives every car's laps and sectors,
    so we can build the timesheet and find the fastest sectors;
  - your traced reference lap gives a live delta at any point of the lap;
  - lap data for all cars gives who is near you on track and what they're
    doing (out-lap, push lap, in-lap).
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Any

from .state import LapTrace, SessionState

DRIVER_GARAGE, DRIVER_FLYING, DRIVER_IN_LAP, DRIVER_OUT_LAP, DRIVER_ON_TRACK = 0, 1, 2, 3, 4


def body_slip_deg(state: SessionState) -> float | None:
    """Angle between where the car points and where it's going: 0 straight,
    90 sideways, 180 backwards. A real spin at Bahrain hit 179; normal driving
    stays under 20."""
    mx = state.motion_ex
    if not mx:
        return None
    vx, _, vz = mx["local_velocity"]
    if math.hypot(vx, vz) < 5:  # m/s; parked or crawling
        return None
    return math.degrees(math.atan2(abs(vx), vz))


@dataclass
class Entry:
    car_idx: int
    name: str
    best_ms: int
    sectors: tuple[int, int, int]  # sectors of the best lap


def _lap_sectors(lap: dict[str, Any]) -> tuple[int, int, int]:
    return lap["sector1_ms"], lap["sector2_ms"], lap["sector3_ms"]


class Timesheet:
    """Best valid lap per car, built from session history packets."""

    def __init__(self, state: SessionState):
        self.state = state

    def entries(self) -> list[Entry]:
        out = []
        for idx, h in self.state.histories.items():
            n = h["best_lap_time_lap_num"]
            if not n or n > len(h["laps"]):
                continue
            lap = h["laps"][n - 1]
            if not lap["lap_time_ms"] or not lap["lap_valid"]:
                continue
            out.append(Entry(idx, self.state.driver_name(idx), lap["lap_time_ms"], _lap_sectors(lap)))
        out.sort(key=lambda e: e.best_ms)
        return out

    def has_rivals(self) -> bool:
        me = self.state.player_idx
        return any(idx != me for idx in self.state.histories)

    def position_for(self, lap_ms: int) -> int:
        """Where a lap of this time would put you on the timesheet."""
        me = self.state.player_idx
        return 1 + sum(1 for e in self.entries() if e.car_idx != me and e.best_ms < lap_ms)

    def leader(self, exclude_me: bool = False) -> Entry | None:
        me = self.state.player_idx
        for e in self.entries():
            if not (exclude_me and e.car_idx == me):
                return e
        return None

    def mine(self) -> Entry | None:
        me = self.state.player_idx
        return next((e for e in self.entries() if e.car_idx == me), None)

    def best_sectors(self) -> list[tuple[int, int] | None]:
        """Fastest valid time for each sector by anyone: [(ms, car_idx), ...]."""
        best: list[tuple[int, int] | None] = [None, None, None]
        for idx, h in self.state.histories.items():
            for lap in h["laps"]:
                for i, ms in enumerate(_lap_sectors(lap)):
                    if ms and lap["valid_flags"] & (1 << (i + 1)):
                        if best[i] is None or ms < best[i][0]:
                            best[i] = (ms, idx)
        return best

    def player_lap(self, lap_num: int) -> dict[str, Any] | None:
        h = self.state.histories.get(self.state.player_idx)
        if h and 0 < lap_num <= len(h["laps"]) and h["laps"][lap_num - 1]["lap_time_ms"]:
            return h["laps"][lap_num - 1]
        return None


class LiveDelta:
    """Time up or down on your reference lap at the current lap distance."""

    def __init__(self, state: SessionState):
        self.state = state
        self._ref: LapTrace | None = None
        self._dist: list[float] = []
        self._time: list[float] = []
        self._samples: list = []
        # Laps that don't make a fair reference (spun, aborted). The engineer
        # shares its set of lost laps here.
        self.excluded: set[int] = set()

    def _load(self, ref: LapTrace) -> None:
        samples = [s for s in ref.samples if s.lap_distance >= 0]
        self._samples = samples
        if not samples:
            self._dist, self._time = [], []
        else:
            t0 = samples[0].session_time
            self._dist = [s.lap_distance for s in samples]
            self._time = [s.session_time - t0 for s in samples]
        self._ref = ref

    def reference(self) -> LapTrace | None:
        valid = [l for n, l in self.state.laps.items()
                 if l.lap_time_ms and not l.invalid and n not in self.excluded]
        return min(valid, key=lambda l: l.lap_time_ms) if valid else None

    def ref_sample_at(self, dist: float):
        """The reference lap's trace sample nearest this lap distance."""
        ref = self.reference()
        if ref is None:
            return None
        if ref is not self._ref:
            self._load(ref)
        if not self._dist or dist < self._dist[0] or dist > self._dist[-1]:
            return None
        i = min(bisect.bisect_left(self._dist, dist), len(self._samples) - 1)
        return self._samples[i]

    def ref_time_at(self, dist: float) -> float | None:
        ref = self.reference()
        if ref is None:
            return None
        if ref is not self._ref:
            self._load(ref)
        if not self._dist or dist < self._dist[0] or dist > self._dist[-1]:
            return None
        i = bisect.bisect_left(self._dist, dist)
        return self._time[min(i, len(self._time) - 1)]

    def seconds(self) -> float | None:
        """Positive = slower than the reference."""
        lap = self.state.lap
        if not lap or lap["lap_distance"] < 0:
            return None
        ref_t = self.ref_time_at(lap["lap_distance"])
        if ref_t is None:
            return None
        return lap["current_lap_time_ms"] / 1000 - ref_t


@dataclass
class Nearby:
    car_idx: int
    name: str
    gap_s: float           # time along the track
    driver_status: int


def traffic(state: SessionState, max_s: float = 15.0) -> tuple[Nearby | None, Nearby | None]:
    """Nearest car on track ahead of and behind you, by time along the track.

    Uses lap distance (wrapped round the track) and your reference pace, or
    50 m/s when there's no reference yet.
    """
    if not state.all_laps or not state.lap or not state.session:
        return None, None
    track = state.session.get("track_length") or 0
    if not track:
        return None, None
    best = state.best_lap()
    speed = track / (best.lap_time_ms / 1000) if best and best.lap_time_ms else 50.0
    me = state.player_idx
    my_d = state.lap["lap_distance"] % track
    ahead = behind = None
    for idx, car in enumerate(state.all_laps):
        if idx == me or car["driver_status"] == DRIVER_GARAGE or car["pit_status"] != 0:
            continue
        if car.get("result_status", 2) not in (2,):  # 2 = active
            continue
        d = (car["lap_distance"] % track - my_d) % track
        gap_ahead = d / speed
        gap_behind = (track - d) / speed
        if gap_ahead <= max_s and (ahead is None or gap_ahead < ahead.gap_s):
            ahead = Nearby(idx, state.driver_name(idx), gap_ahead, car["driver_status"])
        if gap_behind <= max_s and (behind is None or gap_behind < behind.gap_s):
            behind = Nearby(idx, state.driver_name(idx), gap_behind, car["driver_status"])
    return ahead, behind
