"""Run the engineer over a recording, on the recording's own clock, and print
every call with its time. No audio, runs in seconds.

    .venv/bin/python scripts/replay_calls.py recordings/session_XXXX.f1rec
    .venv/bin/python scripts/replay_calls.py recordings/*.f1rec

Useful to check a change against real sessions: what was said, and when.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from f1engineer.calls import CallManager  # noqa: E402
from f1engineer.engineer import Engineer  # noqa: E402
from f1engineer.recording import read_recording  # noqa: E402
from f1engineer.state import SessionState  # noqa: E402
from f1engineer.voice import SilentPlayer, Voice, tone  # noqa: E402


class WordTimedTTS:
    """No real speech: a silent clip about as long as Piper takes to say it."""
    name = "timed"

    def synthesize(self, text: str) -> bytes:
        return tone(440, 0.33 * len(text.split()), rate=8000)


def replay(path: str) -> None:
    clock = [0.0]
    state = SessionState()
    calls = CallManager(state, Voice(WordTimedTTS(), radio=False), SilentPlayer(),
                        clock=lambda: clock[0],
                        log=lambda m: print(f"{clock[0]:7.1f}s {m}"), threaded=False)
    eng = Engineer(state, calls)
    t0 = None
    for t, data in read_recording(path):
        t0 = t0 if t0 is not None else t
        clock[0] = t - t0
        state.feed(data)
        eng.update()
        calls.tick()


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    for path in argv:
        print(f"== {path}")
        replay(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
