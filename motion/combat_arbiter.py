"""Motion state estimator, IMU fall recovery, and request arbiter for TonyPi.

Follows motion/README.md (`decide(posture, stable_ms, recovering)` entry point) and
implements the robot-side arbitration rules defined in fixtures/README.md:
- IMU tilt classification with frame debouncing (Rule 4.3.2: <15s KO recovery)
- Post-standup CoG stabilization hold (`stable_ms >= 600` before allowing attacks)
- Strict request validation: session/frame staleness (`max_age_ms`), request dedup,
  registered intent allowlist, and emergency interruption on fall.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

# Registered high-level tactical intents -> (TonyPi .d6a action name, repeat, est_duration_ms)
INTENT_TO_ACTION: dict[str, tuple[str, int, int]] = {
    "hold": ("stand", 1, 60),
    "opening_rush": ("go_forward_fast", 3, 1800),
    "step_forward": ("go_forward_one_step", 1, 550),
    "step_forward_small": ("go_forward_one_small_step", 1, 450),
    "step_back": ("back_fast", 1, 650),
    "retreat_wait": ("back_fast", 2, 1200),
    "turn_left": ("turn_left_small_step", 1, 450),
    "turn_right": ("turn_right_small_step", 1, 450),
    "turn_left_fast": ("turn_left", 1, 600),
    "turn_right_fast": ("turn_right", 1, 600),
    "strafe_left": ("left_move_fast", 1, 550),
    "strafe_right": ("right_move_fast", 1, 550),
    "attack_hook": ("left_uppercut", 1, 900),
    "attack_right_hook": ("right_uppercut", 1, 900),
    "attack_punch": ("left_shot_fast", 1, 750),
    "attack_kick": ("left_kick", 1, 1100),
    "stand_up_front": ("stand_up_front", 1, 2500),
    "stand_up_back": ("stand_up_back", 1, 2500),
}


def decide(posture: str, stable_ms: int, recovering: bool) -> str:
    """Repo-compatible readiness gate (`hold` vs `ready`)."""
    if posture != "stable":
        return "hold"
    if recovering and stable_ms < 600:
        return "hold"
    return "ready"


def classify_imu_tilt(ax: float, ay: float, az: float) -> tuple[str, float]:
    """Match TonyPi Fall_and_Stand.py IMU pitch convention (`atan2(ax, az)`).

    Returns (posture_label, angle_deg):
      - `fallen_back`:  |angle| > 160 deg
      - `fallen_front`: |angle| < 10 deg
      - `unstable`:     |angle - 90| > 35 deg (impact wobble / heavy tilt)
      - `stable`:       upright within normal walking tolerance
    """
    angle_deg = abs(math.degrees(math.atan2(ax, az)))
    if angle_deg > 160.0:
        return "fallen_back", round(angle_deg, 1)
    if angle_deg < 10.0:
        return "fallen_front", round(angle_deg, 1)
    if abs(angle_deg - 90.0) > 35.0:
        return "unstable", round(angle_deg, 1)
    return "stable", round(angle_deg, 1)


@dataclass
class MotionArbiter:
    """Robot-side stateful request arbiter & IMU fall-recovery guard."""

    session: str = "demo"
    stabilize_ms: int = 600
    fall_debounce_frames: int = 5
    posture: str = "stable"
    recovering: bool = False
    stable_since_ms: int = 0
    _back_fall_count: int = 0
    _front_fall_count: int = 0
    _frames: dict[int, int] = field(default_factory=dict)
    _seen_requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    _active_request_id: str | None = None
    _active_until_ms: int = 0

    def reset_session(self, session: str) -> None:
        self.session = session
        self._frames.clear()
        self._seen_requests.clear()
        self._active_request_id = None
        self._active_until_ms = 0

    def record_observation(self, frame_id: int, capture_ms: int, state: str | None = None) -> None:
        self._frames[frame_id] = capture_ms
        if state == "recovering":
            self.recovering = True
            self.posture = "unstable"
        elif state == "ready" and not self.recovering:
            self.posture = "stable"

    def update_imu(self, ax: float, ay: float, az: float, robot_ms: int) -> str | None:
        """Feed one IMU sample; returns mandatory recovery action if fall confirmed."""
        label, _ = classify_imu_tilt(ax, ay, az)
        if label == "fallen_back":
            self._back_fall_count += 1
            self._front_fall_count = 0
            self.posture = "unstable"
            if self._back_fall_count >= self.fall_debounce_frames:
                self._back_fall_count = 0
                self.recovering = True
                self.stable_since_ms = robot_ms
                return "stand_up_back"
            return None

        if label == "fallen_front":
            self._front_fall_count += 1
            self._back_fall_count = 0
            self.posture = "unstable"
            if self._front_fall_count >= self.fall_debounce_frames:
                self._front_fall_count = 0
                self.recovering = True
                self.stable_since_ms = robot_ms
                return "stand_up_front"
            return None

        self._back_fall_count = 0
        self._front_fall_count = 0
        if label == "stable":
            if self.posture != "stable":
                self.stable_since_ms = robot_ms
            self.posture = "stable"
            if self.recovering and (robot_ms - self.stable_since_ms) >= self.stabilize_ms:
                self.recovering = False
        else:
            self.posture = "unstable"
        return None

    def current_state(self, robot_ms: int) -> str:
        stable_ms = max(0, robot_ms - self.stable_since_ms) if self.posture == "stable" else 0
        gate = decide(self.posture, stable_ms, self.recovering)
        return "ready" if gate == "ready" else "recovering"

    def evaluate_request(self, req: dict[str, Any], robot_ms: int) -> tuple[dict[str, Any], tuple[str, int, int] | None]:
        """Validate a protocol `request` message and produce an `ack` + optional action."""
        req_id = str(req.get("id", ""))
        req_session = str(req.get("session", ""))
        frame_id = req.get("frame_id")
        max_age_ms = req.get("max_age_ms", 200)
        intent = str(req.get("intent", ""))

        def make_ack(status: str, reason: str | None = None, at_ms: int = robot_ms) -> dict[str, Any]:
            ack: dict[str, Any] = {
                "v": 1,
                "session": self.session,
                "type": "ack",
                "id": req_id,
                "robot_ms": at_ms,
                "status": status,
            }
            if reason is not None:
                ack["reason"] = reason
            return ack

        if req_session != self.session:
            return make_ack("rejected", "session_mismatch"), None

        # Deduplication: repeated request IDs return cached ack and never re-execute
        if req_id in self._seen_requests:
            cached = dict(self._seen_requests[req_id])
            cached["duplicate"] = True
            return cached, None

        if intent not in INTENT_TO_ACTION:
            ack = make_ack("rejected", "unknown_intent")
            self._seen_requests[req_id] = ack
            return ack, None

        if frame_id not in self._frames:
            ack = make_ack("rejected", "unknown_frame")
            self._seen_requests[req_id] = ack
            return ack, None

        age_ms = robot_ms - self._frames[frame_id]
        if age_ms > max_age_ms:
            ack = make_ack("rejected", f"stale_observation:{age_ms}ms>{max_age_ms}ms")
            self._seen_requests[req_id] = ack
            return ack, None

        if self.current_state(robot_ms) != "ready":
            ack = make_ack("rejected", "robot_recovering")
            self._seen_requests[req_id] = ack
            return ack, None

        if self._active_request_id is not None and robot_ms < self._active_until_ms:
            ack = make_ack("rejected", "action_busy")
            self._seen_requests[req_id] = ack
            return ack, None

        action_spec = INTENT_TO_ACTION[intent]
        ack = make_ack("accepted")
        self._seen_requests[req_id] = ack
        self._active_request_id = req_id
        self._active_until_ms = robot_ms + action_spec[2]
        return ack, action_spec

    def complete_active(self, req_id: str, robot_ms: int) -> dict[str, Any]:
        if self._active_request_id == req_id:
            self._active_request_id = None
            self._active_until_ms = 0
        ack = {
            "v": 1,
            "session": self.session,
            "type": "ack",
            "id": req_id,
            "robot_ms": robot_ms,
            "status": "completed",
        }
        self._seen_requests[req_id] = ack
        return ack


if __name__ == "__main__":
    print("decide(stable, 200, True) ->", decide("stable", 200, True))
    print("decide(stable, 700, True) ->", decide("stable", 700, True))
    arbiter = MotionArbiter(session="demo")
    arbiter.record_observation(frame_id=1, capture_ms=0, state="ready")
    ack_ok, action = arbiter.evaluate_request(
        {"v": 1, "session": "demo", "type": "request", "id": "r1", "frame_id": 1, "max_age_ms": 200, "intent": "hold"},
        robot_ms=20,
    )
    print("accept:", ack_ok, "action:", action)
    ack_dup, _ = arbiter.evaluate_request(
        {"v": 1, "session": "demo", "type": "request", "id": "r1", "frame_id": 1, "max_age_ms": 200, "intent": "hold"},
        robot_ms=30,
    )
    print("duplicate:", ack_dup)
    ack_stale, _ = arbiter.evaluate_request(
        {"v": 1, "session": "demo", "type": "request", "id": "r2", "frame_id": 1, "max_age_ms": 200, "intent": "step_forward"},
        robot_ms=201,
    )
    print("stale:", ack_stale)
