"""Local hub that feeds the overlay (and any other UI) from the engineer.

The engineer owns the game's UDP stream; the hub re-publishes what UIs need
over HTTP on 127.0.0.1 (standard library only):

    GET /events        Server-Sent Events stream
                         event: state  {connected, trackId, trackLength, lapDistance, lapNum, ...}
                         event: call   {text, priority, corners, duration}  as each call is spoken
    GET /tracks.json   the shared circuit maps (same file the engineer uses)
    GET /health        "ok"
"""

from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import corners as corner_map
from .state import SessionState

DEFAULT_HUB_PORT = 20780
STATE_HZ = 20
STALE_S = 2.0  # no packets for this long = game paused / closed


class Hub:
    def __init__(self, state: SessionState, port: int = DEFAULT_HUB_PORT,
                 host: str = "127.0.0.1", clock=time.monotonic):
        self.state = state
        self.port = port
        self.host = host
        self.clock = clock
        self._clients: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._last_packet = -1e9
        self._last_state_sent = -1e9
        self._server: ThreadingHTTPServer | None = None

    # -- feeding -----------------------------------------------------------
    def packet(self) -> None:
        """Call for every packet received from the game."""
        self._last_packet = self.clock()

    def tick(self) -> None:
        """Call often; publishes the state at most STATE_HZ times a second."""
        now = self.clock()
        if now - self._last_state_sent >= 1.0 / STATE_HZ:
            self._last_state_sent = now
            self.publish("state", self.snapshot())

    def call_played(self, call) -> None:
        """CallManager.on_play listener."""
        self.publish("call", {"text": call.text, "priority": call.priority,
                              "corners": call.corners, "duration": round(call.duration, 2)})

    def snapshot(self) -> dict[str, Any]:
        s = self.state
        live = self.clock() - self._last_packet < STALE_S
        out: dict[str, Any] = {"connected": live, "trackId": None, "trackLength": None,
                               "lapDistance": None, "lapNum": None, "session": None}
        if s.session:
            out.update(trackId=s.session["track_id"], trackLength=s.session["track_length"],
                       session=s.session["session_type_name"])
        if s.lap and live:
            out.update(lapDistance=s.lap["lap_distance"], lapNum=s.lap["current_lap_num"])
        return out

    def publish(self, event: str, data: dict[str, Any]) -> None:
        msg = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()
        with self._lock:
            for q in self._clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:  # a stuck client just misses messages
                    pass

    # -- server ------------------------------------------------------------
    def start(self) -> "Hub":
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):  # keep the console readout clean
                pass

            def do_GET(self):
                if self.path == "/events":
                    hub._serve_events(self)
                elif self.path == "/tracks.json":
                    body = corner_map.DATA.read_bytes()
                    self._send(200, "application/json", body)
                elif self.path == "/health":
                    self._send(200, "text/plain", b"ok")
                else:
                    self._send(404, "text/plain", b"not found")

            def _send(self, code, ctype, body):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def _serve_events(self, handler: BaseHTTPRequestHandler) -> None:
        q: queue.Queue = queue.Queue(maxsize=200)
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()
        q.put(f"event: state\ndata: {json.dumps(self.snapshot())}\n\n".encode())
        with self._lock:
            self._clients.append(q)
        try:
            while True:
                try:
                    msg = q.get(timeout=10)
                except queue.Empty:
                    msg = b": keep-alive\n\n"
                handler.wfile.write(msg)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with self._lock:
                self._clients.remove(q)
