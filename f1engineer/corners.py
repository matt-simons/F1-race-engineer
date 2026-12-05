"""Corner map: which numbered corner the car is at, and which corners a call
mentions.

Corner positions come from data/tracks.json (built by scripts/build_tracks.py)
as a fraction of the lap, so they map onto the game's lap distance with
lap_distance / track_length. The overlay draws its map from the same file.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parent / "data" / "tracks.json"


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def track(track_id: int | None) -> dict[str, Any] | None:
    """Map data for an F1 23 track id (short layouts use the full map)."""
    if track_id is None or track_id < 0:
        return None
    data = load()
    real = data["aliases"].get(str(track_id), track_id)
    return data["tracks"].get(str(real))


def corner_at(track_id: int | None, lap_distance: float, track_length: float,
              window: float = 0.05) -> int | None:
    """Number of the corner nearest the car, if one is within `window` of a
    lap (5% is ~250 m on most tracks); None on a straight or unknown track."""
    t = track(track_id)
    if not t or not t["corners"] or not track_length or lap_distance < 0:
        return None
    frac = (lap_distance / track_length) % 1.0
    best, best_d = None, window
    for c in t["corners"]:
        d = abs(c["frac"] - frac)
        d = min(d, 1.0 - d)  # wrap across the line
        if d <= best_d:
            best, best_d = c["n"], d
    return best


_TURNS = re.compile(r"\bturns?\s+(\d{1,2}(?:\s*(?:,|and|to|-)\s*\d{1,2})*)", re.I)


def mentioned(text: str) -> list[int]:
    """Corner numbers a call mentions: "Turn 4", "Turns 9 and 10", "Turns 11 to 13"."""
    out: list[int] = []
    for m in _TURNS.finditer(text):
        group = m.group(1)
        nums = [int(x) for x in re.findall(r"\d+", group)]
        if len(nums) == 2 and re.search(r"\bto\b|-", group) and nums[0] < nums[1] <= nums[0] + 5:
            nums = list(range(nums[0], nums[1] + 1))
        for n in nums:
            if n not in out:
                out.append(n)
    return out
