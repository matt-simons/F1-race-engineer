import json
import socket
import time
import unittest
import urllib.request

from f1engineer import corners
from f1engineer import packets as P
from f1engineer import simulate as S
from f1engineer.calls import P2
from f1engineer.engineer import Engineer
from f1engineer.hub import Hub
from f1engineer.state import SessionState
from tests.test_engineer import Clock, drive, make


class TestCornerMap(unittest.TestCase):
    def test_every_track_has_numbered_corners(self):
        data = corners.load()
        self.assertGreaterEqual(len(data["tracks"]), 28)
        for t in data["tracks"].values():
            nums = [c["n"] for c in t["corners"]]
            self.assertEqual(nums, list(range(1, len(nums) + 1)), t["name"])
            fracs = [c["frac"] for c in t["corners"]]
            self.assertEqual(fracs, sorted(fracs), t["name"])

    def test_short_layout_uses_full_map(self):
        self.assertEqual(corners.track(22)["name"], "Silverstone")
        self.assertIsNone(corners.track(25))  # Hanoi: no outline
        self.assertIsNone(corners.track(-1))

    def test_corner_at(self):
        t = corners.track(11)  # Monza
        first = t["corners"][0]
        self.assertEqual(corners.corner_at(11, first["frac"] * 5793, 5793), 1)
        last = t["corners"][-1]
        self.assertEqual(corners.corner_at(11, last["frac"] * 5793 + 20, 5793), last["n"])
        self.assertIsNone(corners.corner_at(11, -50, 5793))   # before the line
        self.assertIsNone(corners.corner_at(25, 100, 5000))  # unknown track

    def test_corner_at_wraps_across_the_line(self):
        t = corners.track(7)  # Silverstone: Turn 1 is just after the line
        self.assertEqual(corners.corner_at(7, 5891 - 20, 5891, window=t["corners"][0]["frac"] + 0.01), 1)

    def test_mentioned(self):
        self.assertEqual(corners.mentioned("Front-left locking into Turn 4."), [4])
        self.assertEqual(corners.mentioned("Turns 9 and 10, carry more speed"), [9, 10])
        self.assertEqual(corners.mentioned("Turns 11 to 13 are costing you"), [11, 12, 13])
        self.assertEqual(corners.mentioned("Turn 3, then turn 3 again"), [3])
        self.assertEqual(corners.mentioned("Lap time 1 29.4. P3."), [])


class TestCallCorners(unittest.TestCase):
    def test_corners_read_from_text_and_reported_on_play(self):
        state, clock, player, calls = make()
        played = []
        calls.on_play(played.append)
        calls.say("Front-left locking into Turn 4.", P2)
        calls.say("Lap time 1 29.4.", P2, key="lap")
        calls.tick()
        clock.t += 10
        calls.tick()
        self.assertEqual([c.corners for c in played], [[4], []])

    def test_repeat_keeps_corners(self):
        state, clock, player, calls = make()
        calls.say("Careful at the hairpin.", P2, corners=[6])
        calls.tick()
        clock.t += 10
        calls.repeat_last()
        self.assertEqual(calls.tick().corners, [6])

    def test_track_limits_call_names_the_corner(self):
        state, clock, player, calls = make()
        eng = Engineer(state, calls)
        state.feed(S.session(S.header(P.PACKET_SESSION, 0, 0), track_id=7, track_length=2000))
        drive(state, dist=0.62 * 2000)
        eng.update()
        h = S.header(P.PACKET_LAP_DATA, 1, 1)
        pkt = bytearray(S.lap_data(h, 1, 0.62 * 2000, 1000, 0, invalid=1))
        pkt[29 + 4 + 4 + 2 + 1 + 2 + 1 + 2 + 2 + 12 + 12] = 1  # driver_status: flying lap
        state.feed(bytes(pkt))
        eng.update()
        call = next(c for c in calls.queue if c.key == "invalid")
        self.assertEqual(call.text, "Track limits at Turn 12, that lap's deleted.")
        self.assertEqual(call.corners, [12])


class TestHub(unittest.TestCase):
    def setUp(self):
        self.state = SessionState()
        self.clock = Clock()
        self.hub = Hub(self.state, port=0, clock=self.clock).start()
        self.base = f"http://127.0.0.1:{self.hub.port}"

    def tearDown(self):
        self.hub.stop()

    def test_tracks_and_health(self):
        with urllib.request.urlopen(self.base + "/health", timeout=2) as r:
            self.assertEqual(r.read(), b"ok")
        with urllib.request.urlopen(self.base + "/tracks.json", timeout=2) as r:
            self.assertIn("11", json.load(r)["tracks"])

    def _events(self, n):
        """Open /events and return a function reading the next n SSE messages."""
        sock = socket.create_connection(("127.0.0.1", self.hub.port), timeout=3)
        sock.sendall(b"GET /events HTTP/1.1\r\nHost: x\r\n\r\n")
        f = sock.makefile("rb")
        while f.readline() not in (b"\r\n", b"\n"):
            pass  # headers

        def read():
            out = []
            while len(out) < n:
                event = data = None
                while True:
                    line = f.readline().decode().rstrip("\n")
                    if not line:
                        break
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                if event:
                    out.append((event, data))
            sock.close()
            return out
        return read

    def test_streams_state_and_calls(self):
        read = self._events(3)
        for _ in range(200):  # wait until the hub has registered the client
            if self.hub._clients:
                break
            time.sleep(0.01)
        self.state.feed(S.session(S.header(P.PACKET_SESSION, 0, 0), track_id=11, track_length=5793))
        drive(self.state, dist=1234.0)
        self.hub.packet()
        self.hub.tick()

        class FakeCall:
            text, priority, corners, duration = "Locking into Turn 4.", 1, [4], 1.234
        self.hub.call_played(FakeCall)
        (e0, first), (e1, state), (e2, call) = read()
        self.assertEqual((e0, first["connected"]), ("state", False))
        self.assertEqual(e1, "state")
        self.assertEqual((state["connected"], state["trackId"], state["trackLength"]), (True, 11, 5793))
        self.assertAlmostEqual(state["lapDistance"], 1234.0, places=1)
        self.assertEqual(e2, "call")
        self.assertEqual(call, {"text": "Locking into Turn 4.", "priority": 1, "corners": [4],
                                "duration": 1.23})

    def test_goes_stale_without_packets(self):
        self.hub.packet()
        self.assertTrue(self.hub.snapshot()["connected"])
        self.clock.t += 5
        self.assertFalse(self.hub.snapshot()["connected"])


if __name__ == "__main__":
    unittest.main()
