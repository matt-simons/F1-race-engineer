# F1 23 Race Engineer

A race engineer for F1 23 that reads the game's live telemetry and coaches you over voice: tyre and brake temperatures, wear, lock-ups, traction, braking points, turn-in and race strategy. Urgent calls come from fast local rules; deeper coaching comes from Claude Haiku; speech is a free local voice (Piper).

**Status: Milestones 1–3 done.** It reads the game's telemetry, records sessions, and the engineer talks:
- **Basics:** radio check, lap times and timesheet position, track limits, flags, penalties, and answers to your controller buttons.
- **Qualifying:** debriefs, out-lap prep and traffic.
- **Incidents:** spins, contact, damage and punctures.
- **Coaching:** lock-ups, wheelspin and tyre temperatures, plus race checks on wear, fuel and battery.

- **Lap comparison:** where each lap was won or lost against your best, and why, e.g. "Turn 10 cost you four tenths. Braked 13 metres later, locked up."
- **Haiku coach:** Claude Haiku can phrase these calls more naturally and with more variety. It's optional, and needs an Anthropic API key.

It only talks on straights, never in braking zones. The full plan is in [`docs/PLAN.md`](docs/PLAN.md).

## Requirements
- **Linux (Bazzite, Fedora, SteamOS…)** with F1 23 running through Steam/Proton, or Windows
- Python 3.10 or newer (already on Bazzite)

## Setup on Bazzite / Linux (one-off)
In Desktop Mode, open a terminal (Konsole):
```
git clone https://github.com/matt-simons/F1-race-engineer.git
cd F1-race-engineer
./scripts/setup-linux.sh
```
This makes a private Python environment in `.venv` (if your system Python is newer than 3.13, as on current Bazzite, it uses [uv](https://docs.astral.sh/uv/) to fetch Python 3.12, because Piper's onnxruntime doesn't support newer versions yet) (nothing is installed system-wide, so it's fine on Bazzite's read-only system), installs the free Piper voice, downloads a British male voice (`en_GB-alan-medium`, ~60 MB) into `voices/`, and says a test phrase. Sound plays through PipeWire to your default output, the same place as the game audio.

Then start it with `./engineer.sh`, before or after launching the game.

**Gaming Mode:** in Steam, F1 23 → Properties → Launch Options:
```
/home/YOUR_USER/F1-race-engineer/engineer.sh --with-game %command%
```
(Put any launch options you already use just before `%command%`.) The engineer starts with the game and stops when you quit; its output goes to `recordings/engineer.log`.

## Setup on Windows (one-off)
```
pip install piper-tts
python -m f1engineer download-voice
python -m f1engineer say "Radio check. Box box, box this lap."
```

## Voices
The default is a British male voice (`en_GB-alan-medium`). Other voices: browse [Piper voices](https://rhasspy.github.io/piper-samples/) and pass the name, e.g. `python -m f1engineer download-voice en_GB-northern_english_male-medium`, then `--voice-model voices/en_GB-northern_english_male-medium.onnx`.

If Piper isn't available, the engineer falls back to espeak-ng on Linux (if installed) or the built-in Windows voice, both more robotic, and failing that prints calls as text.

Voice options (for `live`, `replay --speak` and `say`):
| Option | What it does |
|---|---|
| `--voice-engine piper\|espeak\|sapi\|print` | Force an engine (`print` = text only) |
| `--voice-model PATH` | Use a different Piper voice |
| `--no-radio` | Turn off the team-radio effect |

The engineer plays through your default audio output (PipeWire on Linux, the default device on Windows). If you play on a headset, make it the default output.

## Game setup
In F1 23: **Settings → Telemetry Settings**
| Setting | Value |
|---|---|
| UDP Telemetry | On |
| UDP Broadcast Mode | Off |
| UDP IP Address | 127.0.0.1 |
| UDP Port | 20777 |
| UDP Send Rate | 60 Hz |
| UDP Format | 2023 |
| Your Telemetry | Public |

**Controller buttons:** in **Settings → Controls**, bind two spare Xbox controller buttons to **UDP Action 1** and **UDP Action 2** (a free D-pad direction or stick click works well).
| Button | Engineer |
|---|---|
| UDP Action 1 | Repeats the last call |
| UDP Action 2 | Status update: position and gap (race) or best lap (practice), tyres and wear, fuel (race), battery |

Want different buttons? `--repeat-button` / `--status-button` take any name shown in the live readout's "Last event" line (e.g. `DPAD_DOWN`).

## Use
From this folder in a terminal. On Linux, `./engineer.sh` = `live`; for the other commands use `.venv/bin/python -m f1engineer …` (or run `source .venv/bin/activate` first, then `python -m f1engineer …` as below).

```
python -m f1engineer live                 # engineer + live readout, records to recordings/
python -m f1engineer live --mute          # telemetry only, no engineer
python -m f1engineer live --mode race     # force a mode (normally picked from the session)
python -m f1engineer inspect recordings/session_XXXX.f1rec   # laps, assists, packet counts
python -m f1engineer export  recordings/session_XXXX.f1rec   # one CSV per lap
python -m f1engineer replay  recordings/session_XXXX.f1rec --speak   # rerun the engineer on a recording
```

No game handy? Fake a 3-lap session (in a second terminal while `live` is running):
```
python -m f1engineer.simulate
```

## When the engineer talks
| Priority | Examples | When |
|---|---|---|
| P0 flags | Safety car, green flag, red flag, "give the place back" | First in the queue, cuts off anything else |
| P1 urgent | Penalty, damage, spin, button answers | Straight away, cuts off P2 and P3 |
| P2 info | Lap time, position, track limits, DRS | On a straight with time to finish before the next braking zone |
| P3 coaching | Lock-ups, wheelspin, tyre temps | Same as P2, plus a per-lap limit. Never in qualifying: the in-lap debrief lists them |

The next braking zone comes from your best valid lap (or your last lap until you've set one). When you're clearly cruising (well off your best lap's pace, off the brake, wheel straight), that counts as a quiet moment too, so calls still get through on cool-down and in-laps.

Modes come from the session type:
- **Practice:** everything, up to 3 coaching calls a lap.
- **Qualifying:** silent on a push lap except urgent calls. The lap time and your provisional position go out on the straight after the line. If the lap is deleted or you drop more than a second down on your best, the engineer calls it ("That lap's gone, cool the tyres") and the radio opens again.
- **Race:** position changes, DRS, fastest lap, chequered flag; 1 coaching call a lap.

### Timing and session calls (practice and qualifying)
| When | Example |
|---|---|
| Radio check | "Radio check. Bahrain, qualifying. 17 minutes left…" |
| Out-lap, last sector | "Tyres nearly there, 90 degrees. Car ahead 4 seconds, on an out-lap. Back off, make a gap before the line." |
| Car on a push lap closing on your out-/in-lap | "Car behind on a push lap, 2 seconds. Let it through." (urgent) |
| Lap complete | "Lap time 1 35.0. P2 provisionally, eight tenths off." |
| Rival improves past you | "Russell goes P2. You're P6, eight tenths off." (at most every 30 s) |
| In-lap debrief | "P6, eight tenths off Sainz. Fastest sector one of anyone. Sector two is where it's going, 1.1 seconds off Sainz." |
| Back in the garage | "12 minutes left. Time for 2 more runs." |
| 10, 5 and 2 minutes left | "5 minutes left in the session." |
| Chequered flag | "Chequered flag's out. This is the last lap, make it count." |
| Spin (any session) | "You OK? That lap's gone. Careful rejoining." then "Car coming, 2 seconds. Stay off the racing line." |
| Track limits warning | "That's your second track limits warning." |

A push lap counts as gone when it's deleted, when you spin (the car's body slip angle goes past 60°), or when you're more than a second down on your best lap. On your first push lap, with no lap of your own yet, the check is more than 3 s down on the leader's sector times. If you lift where your best lap was flat out, that's taken as you abandoning the lap, and nothing is said. Spun or abandoned laps are never used as a reference or for "personal best" comparisons. A call cut off by an urgent one is repeated afterwards, unless it had nearly finished.

Tyre readiness uses the carcass (inner) temperature: in F1 23 it's about 70 °C out of the garage and about 100 °C on a push lap. Surface temperatures swing too much from corner to corner to be useful here.

### Impacts and damage (every session)
| What happened | Example |
|---|---|
| Contact with another car | "Contact with Russell. No damage showing." |
| Contact plus damage | "Contact with Russell. Front wing damage, both sides, 15 percent. You'll have understeer." |
| Big hit (car stops, or doesn't pick up speed again) | "Big hit. You OK?" (urgent, once a session) |
| Heavy front wing damage (30%+) | "Front wing damage, left side, 34 percent. Box this lap, new nose." (urgent) |
| Floor / diffuser / sidepod | "Floor and diffuser damage, 15 percent. You'll be down on downforce." |
| Gearbox / engine / ERS | "Gearbox damage, 12 percent. Easy on the downshifts." (urgent) |
| Puncture | "Puncture, front left. Box this lap." (urgent) |
| Repaired in the pits | "New nose fitted." |
| Engine failure | "Engine's gone. Park it safely, off the racing line." |

The approach follows [Crew Chief](https://gitlab.com/mr_belowski/CrewChiefV4)'s damage reporting, adapted to what F1 23 sends:
- **Damage** comes from the car damage packet. Changes are gathered for 3 s, so a crash is one call.
- **Contact** comes from the game's collision event.
- **Big hits** come from a sudden drop in speed (over 25 g between samples). They're only confirmed if the car then stops or doesn't pick up speed within 3 s, and they're cancelled if the car goes into the pits: at pit entry the game takes over and brakes the car at about 50 g. The G sensor isn't used, because it reads 30–40 g when the car is placed in the pit box.
- **Punctures** come from tyre pressure. F1 23 keeps both tyres on an axle within 0.1 psi of each other, so one tyre 5 psi below its partner, or under 14 psi, for 2 s counts as a puncture.

A damage call that's no longer true when its turn comes (repaired meanwhile) is dropped. In qualifying, 10% or more wing or floor damage, a big hit or a puncture ends the push lap. These thresholds are first guesses: no real impact or puncture has been recorded yet.

### Coaching: lock-ups, wheelspin, temperatures
| What | Example |
|---|---|
| Lock-up | "Locked the front left into Turn 3." |
| Big lock-up, or the same corner again | "Big lock-up, both fronts, into Turn 3. That's twice at Turn 3. Ease the first squeeze on the brake." |
| Wheelspin | "Wheelspin out of Turn 8. Squeeze the throttle.", and when it repeats in a low gear, "Short-shift." |
| What caused a spin | "You OK? Lost the rear on the throttle out of Turn 11. That lap's gone." |
| Qualifying in-lap debrief | "…Lock-ups into Turns 1 and 10. Wheelspin out of Turn 8." |
| Tyre carcass over 112 °C or under 85 °C (10 s average) | "Rears overheating, 114 degrees. Manage the traction out of the slow corners." |
| Cold brakes behind the safety car | "Brakes are cold, 300 degrees. Keep some heat in them." |
| Race: wear at 40 / 60 / 75% | "Tyres 40 percent worn, about 2.1 a lap. Front right's the worst." |
| Race: fuel short | "Fuel's minus 0.6 laps. Lift and coast into the big stops." (at most every 3 laps) |
| Race: battery under 10% | "Battery's low, 8 percent. Harvest for a lap." |

Thresholds come from your recorded sessions:
- **Lock-ups:** normal hard braking keeps wheel slip around −0.03. A lock-up is slip below −0.3 for 0.1 s, or below −0.5 for 0.05 s. ABS blips (−0.2 to −0.48, very short) don't count.
- **Wheelspin:** rear slip above +0.2 for 0.1 s on the throttle.
- **Spins:** lock-ups and wheelspin while the car is more than 30° sideways are part of a spin. They explain the spin rather than getting their own coaching call.
- **Time trial:** tyre temps (fixed at 100 °C), wear, fuel and battery aren't simulated, so those rules are off there.
- **Brakes:** brakes peak at about 1050 °C in normal driving, so there's no "hot brakes" call.
- **Race checks:** the race rules haven't been checked against a recorded race yet.

### Lap comparison (every lap, against your best)
At the end of each lap, the engineer compares it with your best lap corner by corner. It measures:
- time lost or gained
- brake point (where the braking that ends at the apex began)
- minimum speed
- where you were back to full throttle
- lock-ups and wheelspin

The biggest difference becomes one call:

| Lap | Example |
|---|---|
| Slower lap | "Turn 10 cost you four tenths. Braked 13 metres later, locked up. Back to your old brake marker." |
| New best | "Most of it from Turn 12, two tenths." |

It also works out a **theoretical best**: your best time through each corner from any lap, which shows corners where you've already gone faster. In the Bahrain race, laps 2 and 4 carried about 20 km/h more through Turns 14–15 than the best lap.

Spun or abandoned laps, and a race's standing-start lap, are never used as the reference.

### Haiku coach (optional)
With an Anthropic API key, [Claude Haiku](https://docs.claude.com/en/docs/about-claude/models) phrases these calls:
- end-of-lap coaching
- the qualifying debrief
- race lap-end gaps
- the race start summary and result

Haiku gets the measured facts as compact JSON, the rule-based wording as a draft, the facts it must keep (like "fastest lap of the race"), and the last 12 things the engineer said. It acts as the engineer: it picks what matters, explains why, says what to change, and avoids repeating itself. It never sees raw telemetry.

**Checks on every reply:** a reply that fails any of these is sent back once with what was wrong. If the retry fails too, the draft is said.
- 30 words at most, so it fits a straight
- every number copied from the facts, with no rounding or "about"
- only corners the facts name
- no he/she for other drivers
- no talking about itself or the draft

Every live session writes `recordings/session_….log` with each call, and for coached calls the draft and Haiku's reply side by side.

- **Setup:** `export ANTHROPIC_API_KEY=...`, or `ant auth login`. The startup line says whether the coach is on.
- **Offline is fine:** urgent calls never go through Haiku. If it's slow (over 6 s), down, refuses, or there's no key, the rule-based wording is said instead. After 3 failures in a row it turns itself off for the session.
- **Cost:** Claude Haiku 5.5 at low effort, about $0.0002 a call. A race is a few cents. The total is printed when you stop.
- **Privacy:** what's sent is lap facts, the session context (track, session type, assists, tyres, position) and the AI drivers' names. Nothing else.
- **Off:** `--no-coach`, or `F1ENGINEER_COACH=off`.
- **Try it on a recording:** `.venv/bin/python scripts/replay_calls.py --coach recordings/session_XXXX.f1rec`

### Race advice
- **Lap end:** two short calls. First the lap time (if notable) and gaps. Then, once everyone's sector times for that lap are in, the one piece of advice that matters most:
  - a mistake with its cause ("Turn 10 cost you four tenths. Braked 12 metres later…")
  - where the car ahead is quicker ("Hamilton's quicker in sector two, nine tenths."), or where the car close behind is quicker ("…That's where to defend.")
- **Lock-ups:** single small ones are kept for the debrief. A repeat at the same corner, a big one, or the same wheel locking 3 times is a pattern call with your brake bias: "Front right's locked 3 times now… Bias is 63, try a couple of clicks back."
- **Position calls:** they name the car, e.g. "P3, past Stroll." or "Stroll's through, P4."
- **Lock-up patterns:** at most twice per wheel per session, 90 s apart. Bias advice is given once; if you've already moved the bias, the next call is about the braking instead.
- **Behind the safety car:** no position "moves". Passing a car on track gets "Safety car! Give the place back to Magnussen." straight away (dropped if you already have; fine if the car pitted or was crawling). Closing fast on the queue gets "Easy, you're closing fast on…", once a lap. No lap times, gaps or coaching on safety car laps; "P18 for the restart, Magnussen ahead." at the green flag.
- **Pit stops:** nothing while you're in the pit lane, then "Out in P18, Magnussen ahead."
- **Penalties say why:** "Stop-go penalty, for the collision with Magnussen. Box to serve it."
- **Late damage:** a lost front wing with fewer than 3 laps left is "Stay out, bring it home.", not a stop.
- **Flashbacks** clear the queue (the penalty or damage it was about may not have happened now), and that lap isn't used for comparisons. Safety car, pit and spin laps aren't either.

### Corners
Calls name the corner where it matters, e.g. "That lap's gone, a second down in Turn 2", meaning the corner where the most time went, not where the delta happened to cross a second. Corner maps for 28 tracks come from [Pits n' Giggles](https://github.com/ashwin-nat/pits-n-giggles) (MIT License, see `f1engineer/tracks/NOTICE`).

Controller buttons are ignored in the menus and when paused, and a burst of presses (holding a button, or scrolling a menu with a button that's also bound to a UDP action) counts once. Every press is logged as `[button] …`.

## Checking changes against real sessions
```
.venv/bin/python scripts/replay_calls.py recordings/*.f1rec
```
Runs the engineer over each recording on its own clock and prints every call with its time. It takes seconds and plays no audio.

## Tests
```
python -m unittest discover -s tests -t .
```

## Layout
| File | What it does |
|---|---|
| `f1engineer/packets.py` | Decodes all F1 23 packet types the engineer needs |
| `f1engineer/state.py` | Live session state + per-lap traces keyed by lap distance |
| `f1engineer/listener.py` | UDP listener |
| `f1engineer/recording.py` | Crash-safe session recording and replay |
| `f1engineer/console.py` | Live text readout |
| `f1engineer/voice.py` | Piper / espeak / Windows voice, radio effect, PipeWire or Windows playback |
| `f1engineer/calls.py` | Call manager: priorities, quiet zones, cool-downs, budgets, modes |
| `f1engineer/engineer.py` | What the engineer says and when (events, laps, buttons) |
| `f1engineer/timing.py` | Timesheet, live delta to your best lap, traffic around you |
| `f1engineer/timing_calls.py` | Timing and session calls: debriefs, out-lap prep, time left, lost push laps |
| `f1engineer/damage_calls.py` | Impacts and damage: collisions, big hits, punctures, what broke, what to do |
| `f1engineer/rules.py` | Rules engine: lock-ups, wheelspin, tyre and brake temps, race wear, fuel and battery |
| `f1engineer/race_calls.py` | Race: grid radio check, quiet opening, positions, gaps, result |
| `f1engineer/lapcompare.py` | Corner-by-corner comparison with your best lap; theoretical best |
| `f1engineer/coach.py` | Optional Claude Haiku phrasing, with rule-based fallback |
| `f1engineer/corners.py` | Corner names by lap distance (maps in `f1engineer/tracks/`) |
| `scripts/replay_calls.py` | Print every call the engineer would make over a recording |
| `f1engineer/speech.py` | Radio-style numbers ("1 29.4", "four tenths") |
| `f1engineer/simulate.py` | Builds fake packets for tests and demos |
| `engineer.sh` | Linux launcher (terminal or Steam launch option) |
| `scripts/setup-linux.sh` | One-off Linux setup |

## Roadmap
1. ~~Telemetry in~~ ✅
2. ~~Voice out + call queue + quiet zones + controller buttons~~ ✅
3. ~~Rules engine: lock-ups, wheelspin, temps, wear, fuel, ERS~~ ✅
4. ~~Corner model + reference lap~~ ✅
5. ~~Haiku coach~~ ✅ (built; not yet tried with a real key)
6. Race strategy
7. Post-session review dashboard
