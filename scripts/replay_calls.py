"""Run the engineer over a recording, on the recording's own clock, and print
every call with its time. No audio, runs in seconds.

    .venv/bin/python scripts/replay_calls.py recordings/session_XXXX.f1rec
    .venv/bin/python scripts/replay_calls.py recordings/*.f1rec
    .venv/bin/python scripts/replay_calls.py --coach recordings/session_XXXX.f1rec

--coach phrases calls with Claude Haiku, as live (needs ANTHROPIC_API_KEY or
`ant auth login`; a few cents a race). Each request runs in line, so the
replay pauses while Haiku answers; call times are still the recording's.

Useful to check a change against real sessions: what was said, and when.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from f1engineer.calls import CallManager  # noqa: E402
from f1engineer.coach import Coach  # noqa: E402
from f1engineer.engineer import Engineer  # noqa: E402
from f1engineer.recording import read_recording  # noqa: E402
from f1engineer.state import SessionState  # noqa: E402
from f1engineer.voice import SilentPlayer, Voice, tone  # noqa: E402


class WordTimedTTS:
    """No real speech: a silent clip about as long as Piper takes to say it."""
    name = "timed"

    def synthesize(self, text: str) -> bytes:
        return tone(440, 0.33 * len(text.split()), rate=8000)


def replay(path: str, use_coach: bool = False) -> None:
    clock = [0.0]
    state = SessionState()
    calls = CallManager(state, Voice(WordTimedTTS(), radio=False), SilentPlayer(),
                        clock=lambda: clock[0],
                        log=lambda m: print(f"{clock[0]:7.1f}s {m}"), threaded=False)
    coach = Coach(calls, enabled=use_coach, threaded=False) if use_coach else None
    if coach:
        print(f"[coach] {coach.describe()}")
    eng = Engineer(state, calls, coach=coach)
    t0 = None
    for t, data in read_recording(path):
        t0 = t0 if t0 is not None else t
        clock[0] = t - t0
        state.feed(data)
        eng.update()
        calls.tick()
    if coach and coach.requests:
        print(f"[coach] {coach.requests} requests, {coach.failures} fell back, "
              f"about ${coach.cost():.4f}")


def main(argv: list[str]) -> int:
    use_coach = "--coach" in argv
    paths = [a for a in argv if a != "--coach"]
    if not paths:
        print(__doc__)
        return 2
    for path in paths:
        print(f"== {path}")
        replay(path, use_coach)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
