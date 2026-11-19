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
RECENT_CALLS = 12
PRICE_IN, PRICE_OUT = 0.10 / 1e6, 0.50 / 1e6  # $/token, Claude Haiku 5.5

SYSTEM = """You are a Formula 1 race engineer talking to your driver over team radio during \
an F1 23 session. The driver plays on an Xbox controller.

You get a JSON message: what kind of call this is, the facts measured from telemetry, a \
rule-based draft, and what you said recently. Write what you would actually say on the radio.

How to talk:
- Short. One or two sentences, at most 30 words. The driver is at 300 km/h.
- Calm, specific, British F1 pit-wall style. No filler, no cheerleading every lap.
- Say why, and what to change, when the facts show it: "Turn 10 cost you four tenths. You \
braked later and locked the fronts. Back to your old marker." One fix at a time.
- Credit real progress briefly, and point at free time the driver has already shown \
("You did 109 through 14 on lap 2. That's three tenths.").
- Numbers the way engineers say them: lap times "1 34.8", gaps "1.2", small deltas \
"four tenths", "a tenth", speeds "10 k's" or "10 kilometres an hour". Write distances \
as "13 metres". Never write units as symbols.
- Corner names exactly as given ("Turn 10", "Turns 14 and 15").
- Don't repeat the wording of your recent calls; vary it naturally.
- The draft is correct. Keep every fact in it: each lap time, gap, position, \
"fastest lap of the race", warnings. Copy its numbers exactly as written ("1 35.0" stays \
"1 35.0"); never round or recompute them. You may reword, reorder and add a why from \
the facts, but don't drop or change what the draft says.
- Use only the facts given. Never invent numbers, names, causes or advice the facts \
don't support. Only mention a corner if the facts name it; you don't know where the \
driver is on track right now.
- Other drivers: use their names, or "the car ahead". Don't use he or she for them.
- If there's nothing new worth saying, set say to false.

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
            else:
                out += _spoken_times(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out += _spoken_times(v)
    return out


class _Unsupported(Exception):
    pass


def unsupported(reply: str, source: str) -> list[str]:
    """Corner names and decimal numbers in the reply that the facts and draft
    don't contain: likely made up, so the call falls back to the draft."""
    bad = []
    for m in re.finditer(r"\bTurns? (\d+)(?:(?:,| and| to) (\d+))*", reply):
        for num in re.findall(r"\d+", m.group(0)):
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
            key: str, expires_s: float = 30.0) -> None:
        """Ask the coach to phrase this call. Falls back to `fallback`."""
        if not self.on or self.requests >= MAX_REQUESTS_PER_SESSION:
            if fallback:
                self.calls.say(fallback, priority, key=key, expires_s=expires_s)
            return
        req = Request(kind, facts, fallback, priority, key, expires_s)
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

    def _handle(self, req: Request) -> None:
        self.requests += 1
        payload = {"call": req.kind, "session": self.calls.mode, "facts": req.facts,
                   "draft": req.fallback, "recently_said": self._recent()}
        if self.context:
            try:
                payload["context"] = self.context()
            except Exception:
                pass
        t0 = time.monotonic()
        text = None
        try:
            resp = self.client.messages.create(
                model=self.model,
                max_tokens=2000,
                system=SYSTEM,
                output_config={"effort": "low",
                               "format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[{"role": "user", "content": json.dumps(payload, default=str)}],
            )
            usage = getattr(resp, "usage", None)
            if usage is not None:
                self.tokens_in += getattr(usage, "input_tokens", 0) or 0
                self.tokens_out += getattr(usage, "output_tokens", 0) or 0
            if resp.stop_reason not in ("end_turn", "stop_sequence"):
                raise RuntimeError(f"stop_reason {resp.stop_reason}")
            raw = next(b.text for b in resp.content if b.type == "text")
            out = json.loads(raw)
            if out.get("say") and out.get("text", "").strip():
                text = out["text"].strip()
                source = json.dumps(payload, default=str, ensure_ascii=False) + " " + \
                    " ".join(_spoken_times(payload))
                bad = unsupported(text, source)
                if bad:
                    self.log(f"[coach] used the draft: reply had {', '.join(bad)} not in the "
                             f"facts: {text!r}")
                    text = None
                    raise _Unsupported()
            elif not out.get("say"):
                self.log(f"[coach] chose to stay quiet ({time.monotonic() - t0:.1f} s)")
                return
        except _Unsupported:
            pass  # not an API failure: the coach stays on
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
        else:
            self._failures_in_a_row = 0
        took = time.monotonic() - t0
        if text is None:
            text = req.fallback
        else:
            self.log(f"[coach] {req.kind} in {took:.1f} s")
        if text:
            # The call's expiry counts from when it was asked for, not answered.
            left = req.expires_s - (time.monotonic() - req.created)
            if left > 1:
                self.calls.say(text, req.priority, key=req.key, expires_s=left)


def from_env(calls: CallManager, enabled: bool | None = None, **kw) -> Coach:
    """Coach on unless turned off (F1ENGINEER_COACH=off or enabled=False)."""
    if enabled is None:
        enabled = os.environ.get("F1ENGINEER_COACH", "on").lower() not in ("off", "0", "no")
    return Coach(calls, enabled=enabled, **kw)
