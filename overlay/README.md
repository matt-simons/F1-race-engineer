# Overlay

The race engineer's in-game overlay: a transparent, click-through,
always-on-top Electron window, shown or hidden with a hotkey. For setup and
use, see the [main README](../README.md#in-game-overlay).

![Turn 12 flashing as the engineer calls track limits](docs/screenshot.png)

```
F1 23 ──UDP 20777──▶ engineer (python -m f1engineer live)
                      ├─ calls.py      on_play(call) as each call starts speaking
                      └─ hub.py        http://127.0.0.1:20780
                           /events       SSE: "state" (~20 Hz), "call" {text, corners, duration}
                           /tracks.json  circuit maps (f1engineer/data/tracks.json)
                                │
overlay (Electron) ◀────────────┘
  src/main/main.js        window, hotkeys, tray, config, IPC
  src/main/hub.js         SSE client, reconnects every 2 s
  src/renderer/overlay.js widget frames, drag/resize, layout, radio caption
  src/renderer/widgets/trackMap.js   SVG map, corner badges, flash, car dot
```

* The overlay never reads UDP itself, so the game only needs one telemetry
  target and the engineer and overlay can start in any order.
* **Car position** comes from `lapDistance / trackLength`, placed along the
  outline by fraction of the lap.
* **Corner flash**: each spoken call carries `corners`. They come from the
  call (track limits, corner-cutting warnings) or from "Turn N" / "Turns 9 and
  10" / "Turns 11 to 13" in its text (`f1engineer/corners.py`). The badges
  pulse for the length of the call plus 2 s.

## Development

```bash
npm install
npm start                    # needs the engineer running for live data
npm run dist                 # Windows portable .exe
```

Without the game, run the engineer and the simulator from the repo root:
```bash
python -m f1engineer live --overlay --voice-engine print
python -m f1engineer.simulate --track-limits     # second terminal
```

Settings (`config.json`) and widget positions (`layout.json`) live in the
app's settings folder (tray → *Open settings folder*):

```json
{
  "toggleHotkey": "Shift+F12",
  "editHotkey": "Shift+F11",
  "hubUrl": "http://127.0.0.1:20780",
  "startVisible": true,
  "display": "primary"
}
```

The `F1_HUB_URL` environment variable overrides `hubUrl`; the engineer sets it
when it starts the overlay with `--overlay --hub-port N`.

## Track data and corner numbers

`f1engineer/data/tracks.json` is built by `python scripts/build_tracks.py` from:

* `scripts/f1-circuits.geojson`: circuit outlines from
  [bacinger/f1-circuits](https://github.com/bacinger/f1-circuits) (MIT, see
  `scripts/f1-circuits.LICENSE.md`).
* `scripts/track_meta.py`: maps F1 23 track id → outline, name, race direction
  and the **official corner count**.

Corners are found automatically. The script resamples the outline, measures
curvature and splits it into bends, including chicanes and double apexes. It
keeps the N most significant bends, where N is the official count, and numbers
them from the start/finish line in race direction.

This is a heuristic. On a few tracks a number can land one bend off, or two
numbers can cluster. Catalunya, Hockenheim, Portimão and Shanghai each come up
one or two short. To fix a track, edit its entry in `track_meta.py` and
rebuild:

* `skip=[i]` drops a detected bend (0-based, before renumbering)
* `extra=[0.42]` forces a corner at 42 % of the lap
* `start_shift=0.03` moves the start/finish point along the outline
* `reverse=True` flips direction

Short layouts use the full-circuit map for now. Hanoi has no outline.

## Next ideas

* Learn the real driving line from Motion packets so the map matches the game
  exactly (and feeds the engineer's M4 corner model), and show all 22 cars.
* More widgets: delta, tyre wear/temps, fuel, ERS, gaps, weather forecast.
* Toggle the overlay from a controller button (UDP Action), which would help
  on Wayland.
