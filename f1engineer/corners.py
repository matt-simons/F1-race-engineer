"""Corner names by lap distance, so calls can say "Turn 11" and not a distance.

The track maps in tracks/ come from Pits n' Giggles (MIT License, see
tracks/NOTICE). Each one lists the straights and corners of a circuit by lap
distance, keyed by the game's track id.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

TRACKS_DIR = Path(__file__).parent / "tracks"
EXIT_M = 120  # this far past a corner still counts as "the exit of" it


@lru_cache(maxsize=None)
def _maps() -> dict[int, dict[str, Any]]:
    out = {}
    for f in TRACKS_DIR.glob("*.json"):
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("circuit_number") is not None:
            out[data["circuit_number"]] = data
    return out


def _turns(seg: dict[str, Any]) -> str:
    nums = seg.get("corner_numbers") or [seg.get("corner_number")]
    if len(nums) == 1:
        return f"Turn {nums[0]}"
    return f"Turns {nums[0]} to {nums[-1]}" if len(nums) > 2 else f"Turns {nums[0]} and {nums[1]}"


def corner_at(track_id: int, lap_distance: float) -> str | None:
    """'Turn 3', 'the exit of Turn 11', 'Turns 5 to 7', or None (a straight,
    an unknown track, or a gap in the map)."""
    track = _maps().get(track_id)
    if track is None or lap_distance < 0:
        return None
    corners = [s for s in track["segments"] if s["type"] in ("corner", "complex_corner")]
    for seg in corners:
        if seg["start_m"] <= lap_distance < seg["end_m"]:
            return _turns(seg)
    for seg in corners:
        if seg["end_m"] <= lap_distance < seg["end_m"] + EXIT_M:
            return f"the exit of {_turns(seg)}"
    return None


def sector_boundaries(track_id: int) -> tuple[float, float] | None:
    """Lap distances where sectors 2 and 3 start."""
    track = _maps().get(track_id)
    if not track or "sectors" not in track:
        return None
    return track["sectors"]["s1"], track["sectors"]["s2"]


def _corner_segments(track_id: int) -> list[dict[str, Any]]:
    track = _maps().get(track_id)
    if track is None:
        return []
    return [s for s in track["segments"] if s["type"] in ("corner", "complex_corner")]


def corner_into(track_id: int, lap_distance: float, look_ahead_m: float = 250) -> str | None:
    """The corner you're braking for: the one you're in, or the next one
    within look_ahead_m. 'Turn 3'."""
    for seg in _corner_segments(track_id):
        if seg["start_m"] - look_ahead_m <= lap_distance < seg["end_m"]:
            return _turns(seg)
    return None


def corner_out_of(track_id: int, lap_distance: float, look_back_m: float = 250) -> str | None:
    """The corner you're accelerating out of: the one you're in, or the last
    one within look_back_m. 'Turn 8'."""
    best = None
    for seg in _corner_segments(track_id):
        if seg["start_m"] <= lap_distance < seg["end_m"] + look_back_m:
            best = _turns(seg)  # segments are in order; keep the latest match
    return best
