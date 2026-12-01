"""Computer-side state summary and bounded decision adapter.

Inputs use the shared observation schema. No robot SDK or model account needed.
"""

from collections import deque
import math
import time
import threading
if __package__:
    from .world import RelativeWorld
else:
    from world import RelativeWorld

ALLOWED = {"hold", "search", "turn_left", "turn_right", "approach", "attack"}


class MatchState:
    def __init__(self, focal_px=None):
        self.session = None
        self.last_frame = -1
        self.observation = None
        self.pending = None
        self.last_ack = None
        self.world = RelativeWorld(focal_px=focal_px)

    def update(self, message):
        if message.get("v") != 1 or message.get("type") != "observation":
            raise ValueError("expected v1 observation")
        session, frame = message.get("session"), message.get("frame_id")
        if not isinstance(session, str) or not session or type(frame) is not int:
            raise ValueError("invalid session or frame")
        if session != self.session:
            self.session, self.last_frame, self.pending = session, -1, None
        if frame <= self.last_frame:
            raise ValueError("repeated or old observation")
        self.last_frame, self.observation = frame, message
        if "capture_ms" in message:
            self.world.update(message)

    def acknowledge(self, message):
        if message.get("type") != "ack" or message.get("session") != self.session:
            raise ValueError("ack from wrong session")
        if self.pending is None or message.get("id") != self.pending["id"]:
            raise ValueError("ack for unexpected request")
        if message.get("status") not in {"accepted", "completed", "rejected", "interrupted"}:
            raise ValueError("invalid ack status")
        if self.pending and message.get("id") == self.pending["id"]:
            if message.get("status") in {"completed", "rejected", "interrupted"}:
                self.pending = None
        self.last_ack = message

    def summary(self):
        obs = self.observation or {}
        target = obs.get("target") if isinstance(obs.get("target"), dict) else {}
        result = {"session": self.session, "frame_id": self.last_frame,
                "self_state": obs.get("state", "unknown"),
                "boundary": obs.get("boundary", "unknown"),
                "target_visible": target.get("visible") is True,
                "target_offset_px": target.get("offset_px"),
                "target_distance_m": target.get("distance_m"),
                "target_yaw_deg": target.get("yaw_deg"),
                "pending_action": self.pending["intent"] if self.pending else None}
        result["relative_state"] = self.world.summary()
        return result


class DecisionAdapter:
    """Model callback receives summary and returns a registered intent string."""

    def __init__(self, model=None, timeout_ms=100):
        self.model = model
        self.timeout_ms = timeout_ms
        self.metrics = deque(maxlen=256)
        self._worker = None

    def decide(self, state):
        if __package__:
            from .replay import choose_intent
        else:
            from replay import choose_intent
        summary = state.summary()
        fallback = choose_intent(state.observation or {})
        if state.pending or summary["self_state"] != "ready" or summary["boundary"] == "visible":
            return "hold"
        if self.model is None:
            return fallback
        if self._worker is not None and self._worker.is_alive():
            self.metrics.append({"latency_ms": 0, "error": "previous_call_running"})
            return "hold"
        start = time.perf_counter_ns()
        result = {}
        def invoke():
            try:
                result["proposed"] = self.model(summary)
            except Exception as exc:
                result["error"] = type(exc).__name__
        self._worker = threading.Thread(target=invoke, daemon=True)
        self._worker.start()
        self._worker.join(self.timeout_ms / 1000)
        elapsed = (time.perf_counter_ns() - start) / 1_000_000
        proposed = result.get("proposed")
        error = "timeout" if self._worker.is_alive() else result.get("error")
        if error is None and (type(proposed) is not str or proposed not in ALLOWED):
            error = "invalid_intent"
        if error is None and not summary["target_visible"] and proposed not in {"hold", "search"}:
            error = "target_missing"
        if error is None and proposed == "attack" and (
            not summary["target_visible"] or type(summary["target_distance_m"]) not in (int, float)
            or not math.isfinite(summary["target_distance_m"])
            or summary["target_distance_m"] > .25 or summary["target_distance_m"] <= 0
        ):
            error = "unsafe_attack"
        self.metrics.append({"latency_ms": round(elapsed, 3), "error": error})
        return "hold" if error else proposed
