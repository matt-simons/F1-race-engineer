"""Milestone 5: the Haiku coach, turning the engineer's facts into radio.

The rules engine and lap comparison decide *what* is worth saying and
measure it; Claude Haiku decides how an engineer would say it: picks the one
or two points that matter, explains why, says what to do, and doesn't repeat
itself. It never sees raw telemetry, only a compact JSON summary.

Safety rails:
  - Urgent calls never go through here: they stay instant and rule-based.
  - Every request carries the rule-based wording as a fallback. If the API
    is slow (over TIMEOUT_S), down, refuses, or there's no key or SDK, the
    fallback is said instead, so the engineer always works offline.
  - Runs on a background thread: the 60 Hz telemetry loop never waits.
  - A per-session cap on requests, and token usage logged as it goes.

Model: Claude Haiku 5.5 ($0.10 / $0.50 per million tokens in / out at the
time of writing), low effort for speed. A lap-coaching request is about
1-2k tokens in and 100 out: roughly $0.0002 each.
"""

from __future__ import annotations

import json
import os
import re
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .calls import CallManager

MODEL = "claude-haiku-5-5"
TIMEOUT_S = 6.0
MAX_REQUESTS_PER_SESSION = 300
MAX_FAILURES_IN_A_ROW = 3     # then the coach turns itself off for the session
MAX_WORDS = 30                # longer won't fit a straight; the draft is said instead
RETRIES = 1                   # a rejected reply gets one more try, told what was wrong
RECENT_CALLS = 12
PRICE_IN, PRICE_OUT = 0.10 / 1e6, 0.50 / 1e6  # $/token, Claude Haiku 5.5

SYSTEM = """You are the driver's race engineer on team radio during an F1 23 session. \
The driver is on an Xbox controller and wants to get faster, not just hear numbers.

Each message is JSON: the kind of call, facts measured from telemetry, session context, \
a plain draft (a correct, rule-based fallback), must_say (facts you have to include) and \
what you said recently. Decide what is most worth saying now and say it like a real \
engineer would.

- Be useful. When the facts show a cause, give the reason and one concrete thing to \
change: a brake marker, brake bias clicks, a gentler or later squeeze on the trigger, \
carrying more speed to the apex, short-shifting, where a rival is quicker. One fix at a \
time; skip advice the facts don't support.
- Sound human. Calm in clean air, sharper with a car close behind, warm when a lap or a \
move deserves it (briefly, not every lap). Vary how you start; don't reuse the shape of \
your recent calls. No filler like "copy" or "okay so".
- Short: 25 words at most, count them. It is spoken on a straight before the next \
braking zone; anything longer is thrown away.
- Include every must_say item. You may drop other draft details if something matters \
more, but never contradict the draft.
- Numbers exactly as in the facts or draft, as digits: lap times "1 35.0", gaps \
"2.2 ahead". Never round, never "about", "nearly" or "and a half". Small deltas as "four tenths", "a tenth". Distances "13 metres", speeds \
"10 k's". No unit symbols.
- Every call is spoken several seconds after the moment it's about, so you never know \
where the car is when it's heard. Don't give instructions for "the next corner", "the \
first braking zone" or anything "coming up"; advice is for next time round. Only \
mention a corner or sector the facts name.
- Other drivers: their names or "the car ahead". Never he or she.
- Never talk about yourself, the draft or the facts, and never apologise: every word \
goes straight to the driver's headset.
- No claims about the driver's career, history or what will happen (no "debut", "first \
podium", "you'll win this").
- If there's nothing worth saying beyond what you just said, set say to false.

Reply with JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "boolean"},
        "text": {"type": "string"},
    },
    "required": ["say", "text"],
    "additionalProperties": False,
}


@dataclass
class Request:
    kind: str                       # "lap_coaching", "debrief", "race_lap", "result", ...
    facts: dict[str, Any]
    fallback: str | None            # said if the coach can't answer
    priority: int
    key: str
    expires_s: float
    must_say: list[str] = field(default_factory=list)
    valid: Callable[[], bool] | None = None   # checked again just before it's spoken
    created: float = field(default_factory=time.monotonic)


def _client_available() -> tuple[Any, str]:
    """(client, why_not). The SDK picks up ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN
    or an `ant auth login` profile."""
    try:
        import anthropic
    except ImportError:
        return None, "the anthropic package isn't installed (pip install anthropic)"
    try:
        client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0)
    except Exception as e:  # bad config
        return None, f"couldn't set up the Anthropic client ({e})"
    # The client is created even without credentials and only fails on the
    # first request, so check what it resolved.
    if not any(getattr(client, a, None) for a in ("api_key", "auth_token", "credentials")):
        return None, ("no Anthropic credentials: set ANTHROPIC_API_KEY, or run "
                      "`ant auth login`")
    return client, ""


def _spoken_times(obj) -> list[str]:
    """'1 36.1' for every lap time in the facts (keys ending in _ms)."""
    from .speech import lap_time
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.endswith("_ms") and isinstance(v, int) and v > 10000:
                out.append(lap_time(v))
                m, rest = divmod(round(v / 100), 600)  # also "1 09.1" and "1:09.1"
                out += [f"{m} {rest / 10:04.1f}", f"{m}:{rest / 10:04.1f}"]
            else:
                out += _spoken_times(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out += _spoken_times(v)
    return out


class _Unsupported(Exception):
    pass


_PRONOUNS = [(r"\bhe's\b", "they're"), (r"\bshe's\b", "they're"), (r"\bhe is\b", "they are"),
             (r"\bshe is\b", "they are"), (r"\bhe has\b", "they have"),
             (r"\bshe has\b", "they have"), (r"\bhim\b", "them"), (r"\bhis\b", "their"),
             (r"\bhers\b", "theirs")]


def neutral_pronouns(text: str) -> str:
    """Rewrite the common forms ('hold him off', "he's closing") so a good
    reply isn't thrown away for them; a bare he/she is left for the check."""
    for pattern, repl in _PRONOUNS:
        text = re.sub(pattern, lambda m: repl.capitalize() if m.group(0)[0].isupper() else repl,
                      text, flags=re.I)
    return text


def unsupported(reply: str, source: str) -> list[str]:
    """Corner names and decimal numbers in the reply that the facts and draft
    don't contain: likely made up, so the call falls back to the draft."""
    bad = []
    if len(reply.split()) > MAX_WORDS:
        bad.append(f"{len(reply.split())} words")
    if re.search(r"\b(he|she|him|her|his|hers)\b", reply, re.I):
        bad.append("he/she")
    if re.search(r"\b(and a half|about|roughly|around|nearly)\b", reply, re.I):
        bad.append("an approximate number")
    if re.search(r"\b(sorry|let me|draft|the facts|json|as an ai|i think|apolog)", reply, re.I):
        bad.append("talking about itself or the draft")
    if "?" in reply:  # real: "1 14.7 ahead? No, Piastri is 1.6 ahead"
        bad.append("a question or self-correction")
    if re.search(r"\b(coming up|up next|next (corner|turn|braking zone)|(into|through|at) the "
                 r"(first|next) (corner|turn|braking zone|chicane)|first braking zone|"
                 r"into turn \w+ now)\b", reply, re.I):
        bad.append("an instruction for where the car is now (it's said seconds later)")
    for m in re.finditer(r"\bturns? (\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
                         r"(?:(?:,| and| to) (\d+))*", reply, re.I):
        words = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
                 "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
        found = [words.get(x.lower(), x) for x in re.findall(r"\d+|one|two|three|four|five|"
                                                             r"six|seven|eight|nine|ten",
                                                             m.group(0)[5:], re.I)]
        for num in found:
            if not re.search(rf"\bTurns? (?:[\d, ]+(?:and |to )?)*\b{num}\b", source):
                bad.append(f"Turn {num}")
    for num in re.findall(r"\d+\.\d+", reply):
        if num not in source and num.rstrip("0").rstrip(".") not in source:
            bad.append(num)
    return bad


class Coach:
    def __init__(self, calls: CallManager, client: Any = None, enabled: bool = True,
                 threaded: bool = True, log: Callable[[str], None] | None = None,
                 model: str = MODEL):
        self.calls = calls
        self.log = log or calls.log
        self.model = model
        self.client = client
        self.reason_off = ""
        if enabled and client is None:
            self.client, self.reason_off = _client_available()
        elif not enabled:
            self.reason_off = "turned off"
        self.threaded = threaded
        self.context: Callable[[], dict] | None = None  # session context, set by the engineer
        self.requests = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.failures = 0
        self._failures_in_a_row = 0
        self._q: queue.Queue[Request] = queue.Queue()
        self._thread: threading.Thread | None = None
        if self.client is not None and threaded:
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    @property
    def on(self) -> bool:
        return self.client is not None

    def describe(self) -> str:
        return f"Haiku coach on ({self.model})" if self.on else \
            f"Haiku coach off: {self.reason_off}. Using rule-based phrasing."

    def cost(self) -> float:
        return self.tokens_in * PRICE_IN + self.tokens_out * PRICE_OUT

    # -- public ------------------------------------------------------------------
    def say(self, kind: str, facts: dict[str, Any], fallback: str | None, priority: int,
            key: str, expires_s: float = 30.0, must_say: list[str] | None = None,
            valid: Callable[[], bool] | None = None) -> None:
        """Ask the coach to phrase this call. Falls back to `fallback`."""
        if not self.on or self.requests >= MAX_REQUESTS_PER_SESSION:
            if fallback:
                self.calls.say(fallback, priority, key=key, expires_s=expires_s, valid=valid)
            return
        req = Request(kind, facts, fallback, priority, key, expires_s, list(must_say or []),
                      valid)
        if self.threaded:
            self._q.put(req)
        else:
            self._handle(req)

    # -- internals -----------------------------------------------------------------
    def _worker(self) -> None:
        while True:
            req = self._q.get()
            try:
                self._handle(req)
            except Exception as e:  # never let the coach take the engineer down
                self.log(f"[coach] error: {e}")

    def _recent(self) -> list[str]:
        return [c.text for _, c in self.calls.history[-RECENT_CALLS:]]

    def _ask(self, messages: list[dict]) -> tuple[dict, str]:
        """One request; returns (parsed reply, raw text). Raises on API trouble."""
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=SYSTEM,
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=messages,
        )
        usage = getattr(resp, "usage", None)
        if usage is not None:
            self.tokens_in += getattr(usage, "input_tokens", 0) or 0
            self.tokens_out += getattr(usage, "output_tokens", 0) or 0
        if resp.stop_reason not in ("end_turn", "stop_sequence"):
            raise RuntimeError(f"stop_reason {resp.stop_reason}")
        raw = next(b.text for b in resp.content if b.type == "text")
        return json.loads(raw), raw

    def _handle(self, req: Request) -> None:
        self.requests += 1
        payload = {"call": req.kind, "session": self.calls.mode, "facts": req.facts,
                   "draft": req.fallback, "must_say": req.must_say,
                   "recently_said": self._recent()}
        if self.context:
            try:
                payload["context"] = self.context()
            except Exception:
                pass
        source = json.dumps(payload, default=str, ensure_ascii=False) + " " + \
            " ".join(_spoken_times(payload))
        messages = [{"role": "user", "content": json.dumps(payload, default=str)}]
        t0 = time.monotonic()
        text = None
        try:
            for attempt in range(1 + RETRIES):
                out, raw = self._ask(messages)
                if not out.get("say"):
                    self.log(f"[coach] chose to stay quiet ({time.monotonic() - t0:.1f} s)")
                    self._failures_in_a_row = 0
                    return
                reply = neutral_pronouns(out.get("text", "").strip())
                bad = unsupported(reply, source) if reply else ["an empty reply"]
                if not bad:
                    text = reply
                    break
                self.log(f"[coach] reply {attempt + 1} rejected ({', '.join(bad)}): {reply!r}")
                # Tell it what was wrong and let it try once more.
                messages += [{"role": "assistant", "content": raw},
                             {"role": "user", "content":
                              f"That can't go on the radio: {', '.join(bad)}. Say it again "
                              f"following the rules: 25 words at most, numbers as digits "
                              f"copied from the facts, only corners the facts name, no he or "
                              f"she, nothing about yourself."}]
            self._failures_in_a_row = 0
        except Exception as e:
            self.failures += 1
            self._failures_in_a_row += 1
            self.log(f"[coach] fell back after {time.monotonic() - t0:.1f} s: {e}")
            auth = type(e).__name__ in ("AuthenticationError", "PermissionDeniedError") or \
                "authentication" in str(e).lower()
            if auth or self._failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                self.reason_off = "no valid Anthropic credentials" if auth else \
                    f"{self._failures_in_a_row} failures in a row"
                self.client = None
                self.log(f"[coach] off: {self.reason_off}. Using rule-based phrasing.")
        took = time.monotonic() - t0
        if text is None:
            text = req.fallback
        else:
            self.log(f"[coach] {req.kind} in {took:.1f} s | draft: {req.fallback!r} | "
                     f"haiku: {text!r}")
        if text:
            # The call's expiry counts from when it was asked for, not answered.
            left = req.expires_s - (time.monotonic() - req.created)
            if req.valid is not None and not req.valid():
                self.log(f"[coach] dropped, out of date by the time it was ready: {text!r}")
            elif left > 1:
                self.calls.say(text, req.priority, key=req.key, expires_s=left, valid=req.valid)


def from_env(calls: CallManager, enabled: bool | None = None, **kw) -> Coach:
    """Coach on unless turned off (F1ENGINEER_COACH=off or enabled=False)."""
    if enabled is None:
        enabled = os.environ.get("F1ENGINEER_COACH", "on").lower() not in ("off", "0", "no")
    return Coach(calls, enabled=enabled, **kw)
