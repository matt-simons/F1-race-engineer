"""Milestone 4: compare a lap with your reference lap, corner by corner.

For every corner and straight of the track map (corners.py), works out:
  - time lost or gained through it
  - brake point (start of the braking run that ends at the corner's slowest point)
  - minimum speed
  - where you were back to full throttle after the slowest point
  - lock-ups and wheelspin there (from the rules engine)
and turns the biggest differences into a cause: braked late or early, too
slow at the apex, late on the power, a lock-up, or a poor exit (time lost on
the following straight).

Real example (Bahrain race, lap 4 vs best lap 3): Turn 10 cost 0.41 s,
braked 13 m later, locked both fronts, 64 vs 74 km/h at the apex, and the
exit cost another 0.15 s down the back straight. Turns 14-15 gained 0.38 s,
carrying 111 km/h where the best lap did 89.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from .corners import _maps, _turns
from .state import LapTrace

BRAKE_ON = 0.2
FULL_THROTTLE = 0.9
BRAKE_LOOKBACK_M = 250
BRAKE_GAP_M = 25       # coming off the brake briefly mid-corner is still one braking run
LATE_BRAKE_M = 8       # brake point this much later/earlier is worth saying
# More than this apart, the two laps' slowest points were in different parts
# of a multi-turn complex, so the brake (or throttle) points aren't the same
# zone. Real Las Vegas, Turns 1 to 4: "braked 203 metres later".
MAX_POINT_DIFF_M = 60
SLOWER_APEX_KPH = 5
LATE_THROTTLE_M = 15
WORTH_SAYING_S = 0.15  # a corner difference smaller than this isn't worth the radio


@dataclass
class SegmentDelta:
    name: str              # "Turn 10", "Turns 14 and 15", "Back Straight"
    kind: str              # "corner" or "straight"
    start_m: float
    end_m: float
    time_s: float          # positive = slower than the reference
    brake_m: float | None = None       # brake point difference, positive = later
    min_speed: int | None = None
    ref_min_speed: int | None = None
    throttle_m: float | None = None    # full-throttle point difference, positive = later
    incidents: list[str] = field(default_factory=list)  # "lock-up both fronts", "wheelspin"
    causes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {"where": self.name, "time_s": round(self.time_s, 2)}
        if self.brake_m is not None and abs(self.brake_m) >= LATE_BRAKE_M:
            d["brake_point_m"] = round(self.brake_m)
        if self.min_speed is not None:
            d["min_speed_kph"] = self.min_speed
            d["ref_min_speed_kph"] = self.ref_min_speed
        if self.throttle_m is not None and abs(self.throttle_m) >= LATE_THROTTLE_M:
            d["full_throttle_m"] = round(self.throttle_m)
        if self.incidents:
            d["incidents"] = self.incidents
        if self.causes:
            d["causes"] = self.causes
        return d


class _Trace:
    """A lap's samples from the line, with time and distance for lookups."""

    def __init__(self, lap: LapTrace):
        s = [x for x in lap.samples if x.lap_distance >= 0]
        # keep it monotonic: drop samples where distance went backwards
        out = []
        for x in s:
            if not out or x.lap_distance >= out[-1].lap_distance:
                out.append(x)
        self.samples = out
        t0 = out[0].session_time if out else 0.0
        self.dist = [x.lap_distance for x in out]
        self.time = [x.session_time - t0 for x in out]

    def time_at(self, d: float) -> float | None:
        if not self.dist or d < self.dist[0]:
            return None
        if d > self.dist[-1]:
            # traces stop a few metres short of the line
            return self.time[-1] if d - self.dist[-1] <= 20 else None
        i = bisect.bisect_left(self.dist, d)
        if i == 0:
            return self.time[0]
        d0, d1 = self.dist[i - 1], self.dist[i]
        t0, t1 = self.time[i - 1], self.time[i]
        return t0 if d1 == d0 else t0 + (t1 - t0) * (d - d0) / (d1 - d0)

    def between(self, a: float, b: float):
        i, j = bisect.bisect_left(self.dist, a), bisect.bisect_left(self.dist, b)
        return self.samples[i:j]


def _brake_point(tr: _Trace, start: float, end: float, apex: float) -> float | None:
    """Where the braking run that ends at this corner's slowest point began.
    Walking back from the apex (not forward from a fixed distance) keeps the
    previous corner's braking out of it when corners follow each other."""
    run = tr.between(start - BRAKE_LOOKBACK_M, apex + 1)
    point = None
    for x in reversed(run):
        if x.brake > BRAKE_ON:
            point = x.lap_distance
        elif point is not None and point - x.lap_distance > BRAKE_GAP_M:
            break  # off the brake for a while: that's the previous corner
    return point


def _throttle_point(tr: _Trace, start: float, end: float, after: float) -> float | None:
    for x in tr.between(after, end + 150):
        if x.throttle > FULL_THROTTLE:
            return x.lap_distance
    return None


def segments(track_id: int) -> list[dict]:
    track = _maps().get(track_id)
    return track["segments"] if track else []


def compare(lap: LapTrace, ref: LapTrace, track_id: int,
            incidents: list | None = None) -> list[SegmentDelta]:
    """Per-segment differences of `lap` against `ref`. Empty if the track has
    no map or either lap has no trace."""
    a, r = _Trace(lap), _Trace(ref)
    if not a.samples or not r.samples:
        return []
    out = []
    for seg in segments(track_id):
        s, e = seg["start_m"], seg["end_m"]
        ta0, ta1, tr0, tr1 = a.time_at(s), a.time_at(e), r.time_at(s), r.time_at(e)
        if None in (ta0, ta1, tr0, tr1):
            continue
        is_corner = seg["type"] in ("corner", "complex_corner")
        name = _turns(seg) if is_corner else (seg.get("name") or "the straight")
        d = SegmentDelta(name, "corner" if is_corner else "straight", s, e,
                         (ta1 - ta0) - (tr1 - tr0))
        if is_corner:
            sa, sr = a.between(s, e), r.between(s, e)
            if sa and sr:
                ma = min(sa, key=lambda x: x.speed_kph)
                mr = min(sr, key=lambda x: x.speed_kph)
                d.min_speed, d.ref_min_speed = ma.speed_kph, mr.speed_kph
                ba = _brake_point(a, s, e, ma.lap_distance)
                br = _brake_point(r, s, e, mr.lap_distance)
                if ba is not None and br is not None and abs(ba - br) <= MAX_POINT_DIFF_M:
                    d.brake_m = ba - br
                pa = _throttle_point(a, s, e, ma.lap_distance)
                pr = _throttle_point(r, s, e, mr.lap_distance)
                if pa is not None and pr is not None and abs(pa - pr) <= 1.5 * MAX_POINT_DIFF_M:
                    d.throttle_m = pa - pr
        for inc in incidents or []:
            if inc.lap == lap.lap_num and not inc.sideways and \
                    s - BRAKE_LOOKBACK_M <= inc.distance < e + 100 and inc.corner == name:
                what = f"lock-up {inc.wheels_text()}" if inc.kind == "lockup" else "wheelspin"
                if what not in d.incidents:
                    d.incidents.append(what)
        out.append(d)
    _explain(out)
    return out


def _explain(segs: list[SegmentDelta]) -> None:
    """Fill in likely causes from the measurements."""
    for i, d in enumerate(segs):
        if d.kind != "corner":
            continue
        c = d.causes
        if d.brake_m is not None and d.brake_m >= LATE_BRAKE_M:
            c.append(f"braked {d.brake_m:.0f} m later")
        elif d.brake_m is not None and d.brake_m <= -LATE_BRAKE_M:
            c.append(f"braked {-d.brake_m:.0f} m earlier")
        if any(x.startswith("lock-up") for x in d.incidents):
            c.append("locked up")
        if d.min_speed is not None and d.ref_min_speed is not None:
            diff = d.min_speed - d.ref_min_speed
            if diff <= -SLOWER_APEX_KPH:
                c.append(f"{-diff} km/h slower at the apex")
            elif diff >= SLOWER_APEX_KPH:
                c.append(f"{diff} km/h quicker at the apex")
        if d.throttle_m is not None and d.throttle_m >= LATE_THROTTLE_M:
            c.append(f"full throttle {d.throttle_m:.0f} m later")
        elif d.throttle_m is not None and d.throttle_m <= -LATE_THROTTLE_M:
            c.append(f"full throttle {-d.throttle_m:.0f} m earlier")
        if "wheelspin" in d.incidents:
            c.append("wheelspin on the exit")
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        if nxt and nxt.kind == "straight" and nxt.time_s >= 0.08 and d.time_s > 0:
            straight = nxt.name.lower()
            straight = straight if straight.startswith("the ") else "the " + straight
            c.append(f"poor exit, {nxt.time_s:.2f} s lost down {straight}")


def summary(segs: list[SegmentDelta], lap_delta_s: float | None = None) -> dict:
    """Compact facts for the engineer (and for Haiku): where time went and why."""
    corners = [d for d in segs if d.kind == "corner"]
    losses = sorted((d for d in corners if d.time_s >= WORTH_SAYING_S),
                    key=lambda d: -d.time_s)
    gains = sorted((d for d in corners if d.time_s <= -WORTH_SAYING_S), key=lambda d: d.time_s)
    out = {"biggest_losses": [d.to_dict() for d in losses[:3]],
           "biggest_gains": [d.to_dict() for d in gains[:2]]}
    if lap_delta_s is not None:
        out["lap_delta_s"] = round(lap_delta_s, 3)
    return out


def coaching_line(segs: list[SegmentDelta], new_best: bool) -> str | None:
    """One radio line without an AI: the biggest loss and its cause, or for
    a new best, where it came from."""
    corners = [d for d in segs if d.kind == "corner"]
    if not corners:
        return None
    from . import speech
    if new_best:
        gain = min(corners, key=lambda d: d.time_s)
        if gain.time_s > -WORTH_SAYING_S:
            return None
        why = f", {gain.causes[0]}" if gain.causes else ""
        return f"Most of it from {gain.name}, {speech.delta(-gain.time_s)}{why}."
    loss = max(corners, key=lambda d: d.time_s)
    if loss.time_s < WORTH_SAYING_S:
        return None
    text = f"{loss.name} cost you {speech.delta(loss.time_s)}"
    if loss.causes:
        text += ". " + ", ".join(loss.causes[:2]).capitalize()
    text += "."
    if loss.brake_m is not None and loss.brake_m >= LATE_BRAKE_M:
        text += " Back to your old brake marker."
    elif loss.brake_m is not None and loss.brake_m <= -LATE_BRAKE_M:
        text += " You can brake later there."
    return text


def spoken(text: str) -> str:
    """Units as an engineer says them: '13 m later' -> '13 metres later'."""
    import re
    text = re.sub(r"(\d) m\b", r"\1 metres", text)
    text = text.replace("km/h", "kilometres an hour")
    return re.sub(r"(\d+\.\d+) s\b", r"\1 seconds", text)


def best_segments(laps: dict[int, LapTrace], track_id: int, skip: set[int]) -> dict:
    """Your best time through each corner across all fair laps, and the
    theoretical best lap from adding them up."""
    traces = {n: _Trace(l) for n, l in laps.items()
              if n not in skip and l.lap_time_ms and not l.invalid}
    traces = {n: t for n, t in traces.items() if t.samples}
    if len(traces) < 2:
        return {}
    best_lap = min(traces, key=lambda n: laps[n].lap_time_ms)
    total, gains = 0.0, []
    for seg in segments(track_id):
        s, e = seg["start_m"], seg["end_m"]
        times = {}
        for n, t in traces.items():
            a, b = t.time_at(s), t.time_at(e)
            if a is not None and b is not None:
                times[n] = b - a
        if not times or best_lap not in times:
            return {}
        n = min(times, key=times.get)
        total += times[n]
        gain = times[best_lap] - times[n]
        if n != best_lap and gain >= 0.1 and seg["type"] != "straight":
            gains.append({"where": _turns(seg), "lap": n, "time_s": round(gain, 2)})
    first = segments(track_id)[0]["start_m"] if segments(track_id) else 0
    lead_in = traces[best_lap].time_at(first) or 0.0
    theoretical_ms = int((total + lead_in) * 1000)
    if theoretical_ms >= laps[best_lap].lap_time_ms:
        return {}
    return {"best_lap": best_lap, "theoretical_best_ms": theoretical_ms,
            "free_time": sorted(gains, key=lambda g: -g["time_s"])[:3]}


class LapAnalyst:
    """At the end of each lap: compare it with your reference, keep the facts
    (for the coach), and queue one coaching line if nothing smarter does."""

    def __init__(self, state, calls, rules):
        self.state = state
        self.calls = calls
        self.rules = rules
        self.last_facts: dict | None = None

    def _skip(self) -> set[int]:
        skip = set(self.calls.lost_laps) | set(getattr(self.calls, "dirty_laps", ()))
        if self.calls.mode == "race":
            skip.add(1)  # standing start
        return skip

    def analyse(self, lap: LapTrace) -> dict | None:
        """Facts about this lap against the reference, or None."""
        s = self.state
        if not s.session or not lap.lap_time_ms or lap.invalid:
            return None
        skip = self._skip()
        if lap.lap_num in skip:
            return None
        track = s.session["track_id"]
        others = [l for n, l in s.laps.items() if l is not lap and n not in skip
                  and l.lap_time_ms and not l.invalid]
        if not others:
            return None
        ref = min(others, key=lambda l: l.lap_time_ms)
        new_best = lap.lap_time_ms < ref.lap_time_ms
        segs = compare(lap, ref, track, self.rules.incidents if self.rules else None)
        if not segs:
            return None
        facts = {"lap": lap.lap_num, "lap_time_ms": lap.lap_time_ms,
                 "reference_lap": ref.lap_num, "new_best": new_best,
                 **summary(segs, (lap.lap_time_ms - ref.lap_time_ms) / 1000)}
        tb = best_segments(s.laps, track, skip)
        if tb:
            facts["theoretical_best"] = tb
        facts["_segments"] = segs  # for the fallback line; not sent anywhere
        self.last_facts = facts
        return facts

    def fallback_line(self, facts: dict) -> str | None:
        line = coaching_line(facts["_segments"], facts["new_best"])
        return spoken(line) if line else None
