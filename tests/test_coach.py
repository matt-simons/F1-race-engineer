"""The Haiku coach, against a fake client: no network, no API key needed."""

import json
import unittest
from types import SimpleNamespace

from f1engineer.calls import P2, P3, CallManager
from f1engineer.coach import MAX_FAILURES_IN_A_ROW, Coach
from f1engineer.state import SessionState
from f1engineer.voice import SilentPlayer, Voice

from tests.test_engineer import FakeTTS


class FakeMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **kw):
        self.requests.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, SimpleNamespace):
            return r
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(r))],
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=60))


class FakeClient:
    def __init__(self, *replies):
        self.messages = FakeMessages(replies)


class AuthenticationError(Exception):
    pass


def rig(client=None, enabled=True):
    state = SessionState()
    clock = [100.0]
    calls = CallManager(state, Voice(FakeTTS(), radio=False), SilentPlayer(),
                        clock=lambda: clock[0], log=lambda m: None, threaded=False)
    coach = Coach(calls, client=client, enabled=enabled, threaded=False, log=lambda m: None)
    return calls, coach


DRAFT = "Turn 10 cost you four tenths. Braked 13 metres later, locked up."
FACTS = {"biggest_losses": [{"where": "Turn 10", "time_s": 0.41, "brake_point_m": 13,
                             "causes": ["braked 13 m later", "locked up"]}]}


def queued(calls):
    return [(c.text, c.priority, c.key) for c in calls.queue]


class TestCoach(unittest.TestCase):
    def test_haiku_phrases_the_call(self):
        client = FakeClient({"say": True, "text": "Lost four tenths into 10, you went in "
                                                  "13 metres deeper and locked. Old marker."})
        calls, coach = rig(client)
        coach.context = lambda: {"track": "Bahrain", "lap": 5}
        calls.say("1 34.8. That's the fastest lap of the race.", P2)
        calls.tick()
        coach.say("lap_coaching", FACTS, DRAFT, P3, key="lap_coach")
        self.assertEqual(queued(calls)[-1][0], "Lost four tenths into 10, you went in 13 "
                                               "metres deeper and locked. Old marker.")
        req = client.messages.requests[0]
        self.assertEqual(req["model"], "claude-haiku-5-5")
        self.assertEqual(req["output_config"]["effort"], "low")
        self.assertEqual(req["output_config"]["format"]["type"], "json_schema")
        payload = json.loads(req["messages"][0]["content"])
        self.assertEqual(payload["draft"], DRAFT)
        self.assertEqual(payload["facts"], FACTS)
        self.assertEqual(payload["context"], {"track": "Bahrain", "lap": 5})
        self.assertEqual(payload["recently_said"], ["1 34.8. That's the fastest lap of the race."])
        self.assertAlmostEqual(coach.cost(), 1200 * 0.10e-6 + 60 * 0.50e-6)

    def test_can_choose_silence(self):
        calls, coach = rig(FakeClient({"say": False, "text": ""}))
        coach.say("lap_coaching", FACTS, DRAFT, P3, key="lap_coach")
        self.assertEqual(queued(calls), [])

    def test_falls_back_on_error_and_turns_off_after_repeated_failures(self):
        errors = [TimeoutError("read timeout")] * MAX_FAILURES_IN_A_ROW
        client = FakeClient(*errors)
        calls, coach = rig(client)
        for _ in range(MAX_FAILURES_IN_A_ROW):
            coach.say("lap_coaching", FACTS, DRAFT, P3, key="lap_coach")
            self.assertEqual(queued(calls)[-1][0], DRAFT)
        self.assertFalse(coach.on)
        coach.say("lap_coaching", FACTS, "Next draft.", P3, key="lap_coach2")
        self.assertEqual(queued(calls)[-1][0], "Next draft.")  # no more requests
        self.assertEqual(len(coach.calls.queue), 2)  # same key replaces: latest of each
        self.assertEqual(coach.requests, MAX_FAILURES_IN_A_ROW)  # stopped asking

    def test_bad_credentials_turn_it_off_at_once(self):
        calls, coach = rig(FakeClient(AuthenticationError("invalid x-api-key")))
        coach.say("lap_coaching", FACTS, DRAFT, P3, key="lap_coach")
        self.assertEqual(queued(calls)[-1][0], DRAFT)
        self.assertFalse(coach.on)

    def test_refusal_or_truncation_falls_back(self):
        for reason in ("refusal", "max_tokens"):
            reply = SimpleNamespace(stop_reason=reason, content=[], usage=None)
            calls, coach = rig(FakeClient(reply))
            coach.say("lap_coaching", FACTS, DRAFT, P3, key="lap_coach")
            self.assertEqual(queued(calls)[-1][0], DRAFT)

    def test_off_says_the_draft_straight_away(self):
        calls, coach = rig(enabled=False)
        self.assertFalse(coach.on)
        coach.say("race_lap", {}, "Sainz 1.5 ahead.", P2, key="lap_time")
        self.assertEqual(queued(calls), [("Sainz 1.5 ahead.", P2, "lap_time")])

    def test_answer_too_late_is_dropped(self):
        calls, coach = rig(FakeClient({"say": True, "text": "Late."}))
        import time
        real = time.monotonic
        try:
            start = real()
            time.monotonic = lambda: start  # request made...
            from f1engineer import coach as C
            req = C.Request("lap_coaching", FACTS, DRAFT, P3, "lap_coach", expires_s=5)
            time.monotonic = lambda: start + 10  # ...answered after it expired
            coach._handle(req)
        finally:
            time.monotonic = real
        self.assertEqual(queued(calls), [])


class TestGuard(unittest.TestCase):
    def test_made_up_corner_or_number_uses_the_draft(self):
        for reply in ("Great start, P11. Keep the momentum into Turn 1.",
                      "1 34.9, a clean lap."):
            calls, coach = rig(FakeClient({"say": True, "text": reply},
                                          {"say": True, "text": reply}))  # and the retry
            coach.say("race_lap", {"lap": 3}, "1 35.0. That's the fastest lap of the race.",
                      P2, key="lap_time")
            self.assertEqual(queued(calls)[-1][0], "1 35.0. That's the fastest lap of the race.")
            self.assertTrue(coach.on)  # a bad reply isn't an API failure

    def test_rejected_reply_gets_one_retry_with_feedback(self):
        client = FakeClient({"say": True, "text": "Hamilton's quicker in sector two, he gets "
                                                  "the exit right."},
                            {"say": True, "text": "Hamilton's quicker in sector two, "
                                                  "nine tenths. Match the exit there."})
        calls, coach = rig(client)
        coach.say("race_advice", {"sector": "two", "delta_s": 0.88},
                  "Hamilton's quicker in sector two, nine tenths.", P2, key="advice")
        self.assertEqual(queued(calls)[-1][0],
                         "Hamilton's quicker in sector two, nine tenths. Match the exit there.")
        retry = client.messages.requests[1]["messages"]
        self.assertEqual([m["role"] for m in retry], ["user", "assistant", "user"])
        self.assertIn("he/she", retry[-1]["content"])

    def test_instructions_for_where_the_car_is_now_are_caught(self):
        from f1engineer.coach import unsupported
        for reply in ("Stay focused, the first braking zone is coming up fast.",
                      "Keep it clean into the first corner.",
                      "Big stop at the next corner, careful."):
            self.assertTrue(any("said seconds later" in b for b in unsupported(reply, "")),
                            reply)
        self.assertEqual(unsupported("Great start, up three to P4.", "P4"), [])

    def test_out_of_date_reply_is_dropped(self):
        client = FakeClient({"say": True, "text": "Piastri's right behind, defend."})
        calls, coach = rig(client)
        coach.say("race_advice", {}, "Piastri's quicker in sector three.", P2, key="advice",
                  valid=lambda: False)  # position changed while Haiku was answering
        self.assertEqual(queued(calls), [])

    def test_pronouns_rewritten_not_rejected(self):
        from f1engineer.coach import neutral_pronouns
        self.assertEqual(neutral_pronouns("Piastri 0.1 behind, so keep your head on him."),
                         "Piastri 0.1 behind, so keep your head on them.")
        self.assertEqual(neutral_pronouns("He's closing, hold his car up."),
                         "They're closing, hold their car up.")

    def test_self_correction_is_caught(self):
        from f1engineer.coach import unsupported
        self.assertTrue(unsupported("Lap one done, 1 14.7 ahead? No, Piastri is 1.6 ahead.",
                                    "1 14.7 1.6"))

    def test_zero_padded_lap_time_is_supported(self):
        calls, coach = rig(FakeClient({"say": True, "text": "1 09.1, fastest lap of the race."}))
        coach.say("race_lap", {"lap_time_ms": 69141}, "1 oh 9.1. That's the fastest lap.",
                  P2, key="lap_time")
        self.assertEqual(queued(calls)[-1][0], "1 09.1, fastest lap of the race.")

    def test_meta_text_is_caught(self):
        from f1engineer.coach import unsupported
        self.assertTrue(unsupported("Lap one done, 1 22.1 is not in the car yet, sorry, "
                                    "let me tighten it: Hamilton 1.6 ahead.", "1.6 22.1"))

    def test_lap_time_from_milliseconds_is_supported(self):
        calls, coach = rig(FakeClient({"say": True, "text": "1 36.1 that lap. Sainz 1.5 ahead."}))
        coach.say("race_lap", {"lap_time_ms": 96102}, "Sainz 1.5 ahead.", P2, key="lap_time")
        self.assertEqual(queued(calls)[-1][0], "1 36.1 that lap. Sainz 1.5 ahead.")

    def test_real_bad_replies_from_the_montreal_run_are_caught(self):
        from f1engineer.coach import unsupported
        src = json.dumps({"facts": {"gap_ahead": 2.2, "where": "Turn 10"},
                          "draft": "Hamilton 2.2 ahead. Gap behind 0.5."})
        cases = {
            "Lovely start. You're third now, keep that momentum into turn one.": "Turn 1",
            "Hamilton's quicker in sector two, so that's where he's finding time.": "he/she",
            "Hamilton two and a half up the road.": "an approximate number",
            "Lap four, not your best this time. The lock-up and wheelspin cost you four "
            "tenths; brake a touch later and squeeze the throttle gently out. One lap to "
            "go, Hamilton 2.2 up, Stroll a tenth behind.": "words",  # real: 38 words
        }
        for reply, problem in cases.items():
            bad = unsupported(reply, src)
            self.assertTrue(any(problem in b for b in bad), (reply, bad))

    def test_supported_reply_passes(self):
        from f1engineer.coach import unsupported
        src = json.dumps({"facts": {"where": "Turns 14 and 15", "gap": 0.45},
                          "draft": "Turn 10 cost you four tenths. Norris 0.9 ahead."})
        self.assertEqual(unsupported("Turn 10 again, and 14 and 15. Norris 0.9 ahead, "
                                     "gap behind 0.45.", src), [])
        self.assertEqual(unsupported("Turns 14 and 15 cost three tenths.", src), [])
        self.assertEqual(unsupported("Turn 3 next. 1.2 ahead.", src), ["Turn 3", "1.2"])


class TestEngineerUsesCoach(unittest.TestCase):
    def test_lap_coaching_facts_are_json_and_have_no_internals(self):
        from tests.test_lapcompare import lap, T10
        from f1engineer.engineer import Engineer
        from f1engineer import simulate as S, packets as P
        client = FakeClient({"say": True, "text": "Turn 10 again, four tenths."})
        state = SessionState()
        calls = CallManager(state, Voice(FakeTTS(), radio=False), SilentPlayer(),
                            clock=lambda: 0.0, log=lambda m: None, threaded=False)
        coach = Coach(calls, client=client, threaded=False, log=lambda m: None)
        eng = Engineer(state, calls, coach=coach)
        state.feed(S.session(S.header(P.PACKET_SESSION, 0, 0), track_id=3, session_type=1,
                             track_length=5408))
        state.laps[3] = lap(3)
        state.laps[4] = lap(4, {T10[0]: {"brake_shift": 15, "apex": 18.0}})
        eng._lap_coaching(state.laps[4])
        payload = json.loads(client.messages.requests[0]["messages"][0]["content"])
        self.assertEqual(payload["call"], "lap_coaching")
        self.assertNotIn("_segments", payload["facts"])
        self.assertEqual(payload["facts"]["biggest_losses"][0]["where"], "Turn 10")
        self.assertEqual(payload["context"]["track"], "Bahrain")
        self.assertIn("Turn 10 cost you", payload["draft"])
        self.assertEqual(calls.queue[-1].text, "Turn 10 again, four tenths.")


if __name__ == "__main__":
    unittest.main()
