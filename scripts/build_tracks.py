"""Build f1engineer/data/tracks.json: circuit maps with numbered corners.

    python scripts/build_tracks.py

Input: scripts/f1-circuits.geojson (outlines from bacinger/f1-circuits, MIT)
and scripts/track_meta.py (F1 23 track id -> outline, direction, official
corner count). Each track gets a resampled centre line in metres (y down, for
SVG), the start/finish at point 0, and numbered corners found from curvature.
Both the engineer (to name corners) and the overlay (to draw them) use it.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from track_meta import ALIASES, TRACKS  # noqa: E402

OUT = HERE.parent / "f1engineer" / "data" / "tracks.json"

STEP = 5.0          # resample spacing (m)
SMOOTH_SIGMA = 18.0  # curvature smoothing (m)
OUT_STEP = 10.0     # spacing of points written out (m)
# Thresholds are loosened in turn until at least the official count is found.
LEVELS = [(1 / 450, 10), (1 / 600, 8), (1 / 800, 6), (1 / 1100, 5), (1 / 1600, 4)]


def wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def project(coords):
    lat0 = sum(c[1] for c in coords) / len(coords)
    lon0 = sum(c[0] for c in coords) / len(coords)
    kx = 111320 * math.cos(math.radians(lat0))
    ky = 110540
    return [((lon - lon0) * kx, -(lat - lat0) * ky) for lon, lat in coords]  # north up


def close_loop(pts):
    if math.dist(pts[0], pts[-1]) < 0.5:
        pts = pts[:-1]
    return pts


def resample(pts, step):
    loop = pts + [pts[0]]
    out, carry = [], 0.0
    for (x0, y0), (x1, y1) in zip(loop, loop[1:]):
        length = math.hypot(x1 - x0, y1 - y0)
        d = carry
        while d < length:
            t = d / length
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
            d += step
        carry = d - length
    return out


def signed_area(pts):
    """Positive = clockwise on screen (y down)."""
    n = len(pts)
    return sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
               for i in range(n)) / 2


def curvature(pts):
    """Smoothed signed curvature (rad/m) at each point; + = right turn."""
    n = len(pts)
    head = [math.atan2(pts[(i + 1) % n][1] - p[1], pts[(i + 1) % n][0] - p[0])
            for i, p in enumerate(pts)]
    turn = [wrap(head[(i + 1) % n] - head[i]) for i in range(n)]
    s = SMOOTH_SIGMA / STEP
    r = math.ceil(s * 3)
    w = [math.exp(-(j * j) / (2 * s * s)) for j in range(-r, r + 1)]
    wsum = sum(w)
    return [sum(turn[(i + j) % n] * w[j + r] for j in range(-r, r + 1)) / wsum / STEP
            for i in range(n)]


def detect_bends(k, min_k, min_angle):
    n = len(k)
    # start scanning on a straight so no bend wraps around index 0
    s0 = min(range(n), key=lambda i: abs(k[i]))
    regions, cur = [], None
    for jj in range(n + 1):
        j = (s0 + jj) % n
        sign = (1 if k[j] > 0 else -1) if abs(k[j]) > min_k else 0
        if cur and (sign != cur["sign"] or jj == n):
            regions.append(cur)
            cur = None
        if sign and not cur:
            cur = {"sign": sign, "idx": []}
        if cur:
            cur["idx"].append(j)

    # Split a region where curvature has distinct peaks (double apexes,
    # same-direction esses): a dip below 55% of the smaller peak.
    bends = []
    for reg in regions:
        idx = reg["idx"]
        a = [abs(k[j]) for j in idx]
        peaks = [i for i in range(len(a))
                 if (i == 0 or a[i] >= a[i - 1]) and (i == len(a) - 1 or a[i] > a[i + 1])]
        kept = []
        for p in peaks:
            if kept:
                last = kept[-1]
                if min(a[last:p + 1]) > 0.55 * min(a[last], a[p]):
                    if a[p] > a[last]:
                        kept[-1] = p
                    continue
            kept.append(p)
        start = 0
        for pi, p in enumerate(kept):
            end = len(a) - 1
            if pi < len(kept) - 1:
                q = kept[pi + 1]
                end = min(range(p, q + 1), key=lambda i: a[i])
            angle = sum(k[idx[i]] for i in range(start, end + 1)) * STEP
            bends.append({"sign": reg["sign"], "angle": angle, "apex": idx[p]})
            start = end + 1
    return [b for b in bends if abs(math.degrees(b["angle"])) >= min_angle]


def find_bends(k, want):
    bends = []
    for min_k, min_angle in LEVELS:
        bends = detect_bends(k, min_k, min_angle)
        if len(bends) >= want:
            break
    return bends


def build_track(track_id, meta, feature):
    pts = close_loop(project(feature["geometry"]["coordinates"]))
    if meta.get("dir"):
        clockwise = signed_area(pts) > 0
        if (meta["dir"] == "cw") != clockwise:
            pts = [pts[0]] + pts[1:][::-1]
    if meta.get("reverse"):
        pts = [pts[0]] + pts[1:][::-1]
    if meta.get("start_shift"):
        i = round(meta["start_shift"] * len(pts))
        pts = pts[i:] + pts[:i]

    rs = resample(pts, STEP)
    n = len(rs)
    k = curvature(rs)

    bends = find_bends(k, meta["corners"])
    if len(bends) > meta["corners"]:
        keep = sorted(bends, key=lambda b: -abs(b["angle"]))[:meta["corners"]]
        bends = [b for b in bends if b in keep]
    bends.sort(key=lambda b: b["apex"])
    if meta.get("skip"):
        bends = [b for i, b in enumerate(bends) if i not in meta["skip"]]
    for frac in meta.get("extra", []):
        apex = round(frac * n) % n
        bends.append({"apex": apex, "sign": 1 if k[apex] >= 0 else -1, "angle": 0.0})
    bends.sort(key=lambda b: b["apex"])

    corners = []
    for i, b in enumerate(bends):
        p, q = rs[b["apex"]], rs[(b["apex"] + 1) % n]
        hx, hy = q[0] - p[0], q[1] - p[1]
        hl = math.hypot(hx, hy) or 1.0
        # label sits on the outside of the bend, away from the turn direction
        nx, ny = (-hy / hl) * -b["sign"], (hx / hl) * -b["sign"]
        corners.append({
            "n": i + 1,
            "frac": round(b["apex"] / n, 4),
            "x": round(p[0], 1), "y": round(p[1], 1),
            "nx": round(nx, 3), "ny": round(ny, 3),
            "dir": "R" if b["sign"] > 0 else "L",
            "angle": round(abs(math.degrees(b["angle"]))),
        })

    every = round(OUT_STEP / STEP)
    line = [[round(x, 1), round(y, 1)] for i, (x, y) in enumerate(rs) if i % every == 0]
    xs, ys = [p[0] for p in line], [p[1] for p in line]
    return {
        "id": track_id,
        "name": meta["name"],
        "circuit": feature["properties"]["Name"],
        "length": round(n * STEP),
        "bounds": [min(xs), min(ys), max(xs), max(ys)],
        "points": line,
        "corners": corners,
    }


def main() -> int:
    geo = json.loads((HERE / "f1-circuits.geojson").read_text(encoding="utf-8"))
    by_id = {f["properties"]["id"]: f for f in geo["features"]}
    out = {"source": "bacinger/f1-circuits (MIT)", "tracks": {}, "aliases": ALIASES}
    for track_id, meta in TRACKS.items():
        feature = by_id.get(meta["geo"])
        if not feature:
            print(f"missing outline {meta['geo']}")
            continue
        t = build_track(track_id, meta, feature)
        out["tracks"][str(track_id)] = t
        flag = f"  <-- expected {meta['corners']}" if len(t["corners"]) != meta["corners"] else ""
        print(f"{track_id:2d} {meta['name']:<20} {len(t['corners'])} corners{flag}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT.relative_to(HERE.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
