"""Motion state estimator, IMU fall recovery, and request arbiter for TonyPi.

Hardened against all P1-P3 review findings:
- Finite & gravity-norm checks on IMU samples (`NaN`, `Inf`, `bool`, and `(0,0,0)` rejected).
- Default `posture="unknown"` when `require_imu=True`, plus IMU staleness lock (`imu_max_age_ms`)
  and continuous fresh-sample requirement (`stabilize_ms`) before returning `ready`.
- Rejects negative observation age (`future_observation`) as well as `age_ms > max_age_ms`.
- Every mapped `.d6a` action in `INTENT_TO_ACTION` is verified against `reference/TonyPi/ActionGroups`
  and compiled `local/actions/combat_*.d6a` files on startup (`validate_action_table`).
- Supports clean preemption (`interrupt_active`) and execution-failure ACKs (`fail_active`).
"""

from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REFERENCE_ACTION_DIR = ROOT / "reference" / "TonyPi" / "ActionGroups"
LOCAL_ACTION_DIR = ROOT / "local" / "actions"
CUSTOM_ACTION_SCRIPTS = (
    ROOT / "actions" / "combat_opening_rush.py",
    ROOT / "actions" / "combat_upright_shove.py",
    ROOT / "actions" / "combat_retreat_guard.py",
)

# Verified high-level intents -> (TonyPi .d6a name, repeat, est_duration_ms)
# Every action below exists in reference/TonyPi/ActionGroups/ or actions/combat_*.py!
INTENT_TO_ACTION: dict[str, tuple[str, int, int]] = {
    "hold": ("stand", 1, 60),
    "search": ("turn_left_small_step", 1, 450),
    "turn_left": ("turn_left_small_step", 1, 450),
    "turn_right": ("turn_right_small_step", 1, 450),
    "turn_left_fast": ("turn_left_fast", 1, 600),
    "turn_right_fast": ("turn_right_fast", 1, 600),
    "approach": ("go_forward_one_step", 1, 550),
    "step_forward": ("go_forward_one_step", 1, 550),
    "step_forward_small": ("go_forward_one_small_step", 1, 450),
    "step_back": ("back_fast", 1, 650),
    "strafe_left": ("left_move_fast", 1, 550),
    "strafe_right": ("right_move_fast", 1, 550),
    "opening_rush": ("combat_opening_rush", 1, 1320),
    "attack": ("combat_upright_shove", 1, 1210),
    "attack_shove": ("combat_upright_shove", 1, 1210),
    "retreat": ("combat_retreat_guard", 1, 1470),
    "retreat_wait": ("combat_retreat_guard", 1, 1470),
    "stand_up_front": ("stand_up_front", 1, 5500),
    "stand_up_back": ("stand_up_back", 1, 5200),
}


def ensure_custom_actions_built() -> None:
    """Compile repo `actions/combat_*.py` into `local/actions/*.d6a` if not yet built."""
    missing = [s for s in CUSTOM_ACTION_SCRIPTS if s.exists() and not (LOCAL_ACTION_DIR / f"{s.stem}.d6a").exists()]
    if not missing:
        return
    import sys as _sys

    actions_dir = str(ROOT / "actions")
    added = False
    if actions_dir not in _sys.path:
        _sys.path.insert(0, actions_dir)
        added = True
    try:
        from export_d6a import export_action

        for script in missing:
            ns: dict[str, Any] = {"__file__": str(script)}
            exec(compile(script.read_text(encoding="utf-8"), str(script), "exec"), ns)
            export_action(str(script), ns["KEYFRAMES"])
    finally:
        if added and actions_dir in _sys.path:
            _sys.path.remove(actions_dir)


def inspect_d6a_file(path: Path) -> int:
    """Verify `.d6a` SQLite schema & positive frame durations; returns total duration ms."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing action file: {path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        cols = [c[1] for c in db.execute("PRAGMA table_info(ActionGroup)")]
        servos = [f"Servo{i}" for i in range(1, len(cols) - 1)]
        if not servos or cols != ["Index", "Time", *servos]:
            raise ValueError(f"Invalid ActionGroup schema in {path.name}: {cols}")
        rows = list(db.execute('SELECT * FROM ActionGroup ORDER BY "Index"'))
    if not rows or any(type(r[1]) is not int or r[1] <= 0 for r in rows):
        raise ValueError(f"Empty or invalid frame durations in {path.name}")
    if any(type(v) is not int or not 0 <= v <= 1000 for r in rows for v in r[2:]):
        raise ValueError(f"Invalid servo pulse in {path.name}")
    return sum(r[1] for r in rows)


def validate_action_table(
    intent_map: dict[str, tuple[str, int, int]] = INTENT_TO_ACTION,
    search_dirs: tuple[Path, ...] = (LOCAL_ACTION_DIR, REFERENCE_ACTION_DIR),
    auto_build_custom: bool = True,
) -> dict[str, Path]:
    """Verify every mapped action exists on disk and is a valid `.d6a`; returns name->Path."""
    if auto_build_custom:
        ensure_custom_actions_built()
    resolved: dict[str, Path] = {}
    for intent, (action_name, repeat, _est_ms) in intent_map.items():
        if type(repeat) is not int or repeat <= 0:
            raise ValueError(f"Invalid repeat count for intent {intent!r}: {repeat!r}")
        found: Path | None = None
        for d in search_dirs:
            candidate = d / f"{action_name}.d6a"
            if candidate.is_file():
                found = candidate
                break
        if found is None:
            raise FileNotFoundError(f"Intent {intent!r} references missing action {action_name!r}.d6a")
        if action_name not in resolved:
            inspect_d6a_file(found)
            resolved[action_name] = found
    # Preserve the vendor backward gait start/end phases in the direct player.
    if "back_fast" in resolved:
        for name in ("back_start", "back_end"):
            path = resolved["back_fast"].parent / (name + ".d6a")
            inspect_d6a_file(path)
            resolved[name] = path
    return resolved


def decide(posture: str, stable_ms: int, recovering: bool) -> str:
    """Repo-compatible readiness gate (`hold` vs `ready`)."""
    if posture != "stable":
        return "hold"
    if type(stable_ms) is not int or stable_ms < 0:
        return "hold"
    if recovering and stable_ms < 600:
        return "hold"
    return "ready"


def _is_valid_number(x: Any) -> bool:
    return type(x) in (int, float) and math.isfinite(x)


def classify_imu_tilt(ax: Any, ay: Any, az: Any) -> tuple[str, float | None]:
    """Match TonyPi Fall_and_Stand.py IMU convention (`atan2(ax, az)`) with strict finite checks.

    Returns `(posture_label, angle_deg)`:
      - `unknown`:      NaN, Inf, non-numeric, or implausible gravity vector norm
      - `fallen_back`:  |angle| > 160 deg
      - `fallen_front`: |angle| < 10 deg
      - `unstable`:     |angle - 90| > 35 deg (impact wobble / heavy tilt)
      - `stable`:       upright within normal walking tolerance
    """
    if not (_is_valid_number(ax) and _is_valid_number(ay) and _is_valid_number(az)):
        return "unknown", None
    fax, fay, faz = float(ax), float(ay), float(az)
    norm = math.sqrt(fax * fax + fay * fay + faz * faz)
    if not math.isfinite(norm) or norm < 2.0 or norm > 40.0:
        return "unknown", None
    if abs(math.degrees(math.atan2(fay, math.hypot(fax, faz)))) > 35 or fax < -2.0:
        return "unstable", None
    angle_deg = abs(math.degrees(math.atan2(fax, faz)))
    if not math.isfinite(angle_deg):
        return "unknown", None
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
    imu_max_age_ms: int = 500
    fall_debounce_frames: int = 5
    require_imu: bool = True
    intent_map: dict[str, tuple[str, int, int]] = field(default_factory=lambda: dict(INTENT_TO_ACTION))

    posture: str = field(init=False)
    recovering: bool = field(init=False)
    stable_since_ms: int | None = field(default=None, init=False)
    last_imu_ms: int | None = field(default=None, init=False)
    _back_fall_count: int = field(default=0, init=False)
    _front_fall_count: int = field(default=0, init=False)
    _frames: dict[int, int] = field(default_factory=dict, init=False)
    _seen_requests: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    _active_request_id: str | None = field(default=None, init=False)
    _active_until_ms: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.require_imu:
            self.posture = "unknown"
            self.recovering = True
            self.stable_since_ms = None
        else:
            self.posture = "stable"
            self.recovering = False
            self.stable_since_ms = 0

    def reset_session(self, session: str) -> None:
        self.session = session
        self._frames.clear()
        self._seen_requests.clear()
        self._active_request_id = None
        self._active_until_ms = 0

    def mark_imu_failure(self) -> None:
        """Lock arbiter into recovering state when an IMU read fails or returns invalid data."""
        self.posture = "unknown"
        self.recovering = True
        self.stable_since_ms = None
        self._back_fall_count = 0
        self._front_fall_count = 0

    def record_observation(self, frame_id: int, capture_ms: int, state: str | None = None) -> None:
        if type(frame_id) is not int or type(capture_ms) is not int or capture_ms < 0:
            raise ValueError(f"Invalid frame_id/capture_ms: {frame_id!r}, {capture_ms!r}")
        self._frames[frame_id] = capture_ms
        while len(self._frames) > 128:
            del self._frames[next(iter(self._frames))]
        if not self.require_imu:
            if state == "recovering":
                self.recovering = True
                self.posture = "unstable"
                self.stable_since_ms = None
            elif state == "ready" and not self.recovering:
                self.posture = "stable"
                if self.stable_since_ms is None:
                    self.stable_since_ms = capture_ms

    def update_imu(self, ax: Any, ay: Any, az: Any, robot_ms: int) -> str | None:
        """Feed one IMU sample; returns mandatory recovery action if fall confirmed."""
        if type(robot_ms) is not int or robot_ms < 0:
            self.mark_imu_failure()
            return None
        if self.last_imu_ms is not None and robot_ms < self.last_imu_ms:
            self.mark_imu_failure()
            return None
        # If previous sample was stale, require a fresh stabilization window
        if self.last_imu_ms is not None and (robot_ms - self.last_imu_ms) > self.imu_max_age_ms:
            self.recovering = True
            self.stable_since_ms = None

        label, _ = classify_imu_tilt(ax, ay, az)
        if label == "unknown":
            self.mark_imu_failure()
            return None

        self.last_imu_ms = robot_ms

        if label == "fallen_back":
            self._back_fall_count += 1
            self._front_fall_count = 0
            self.posture = "unstable"
            self.recovering = True
            self.stable_since_ms = None
            if self._back_fall_count >= self.fall_debounce_frames:
                self._back_fall_count = 0
                return "stand_up_back"
            return None

        if label == "fallen_front":
            self._front_fall_count += 1
            self._back_fall_count = 0
            self.posture = "unstable"
            self.recovering = True
            self.stable_since_ms = None
            if self._front_fall_count >= self.fall_debounce_frames:
                self._front_fall_count = 0
                return "stand_up_front"
            return None

        self._back_fall_count = 0
        self._front_fall_count = 0
        if label == "stable":
            if self.posture != "stable" or self.stable_since_ms is None:
                self.stable_since_ms = robot_ms
            self.posture = "stable"
            if self.recovering and (robot_ms - self.stable_since_ms) >= self.stabilize_ms:
                self.recovering = False
        else:
            self.posture = "unstable"
            self.recovering = True
            self.stable_since_ms = None
        return None

    def is_imu_fresh(self, robot_ms: int) -> bool:
        if not self.require_imu:
            return True
        if self.last_imu_ms is None:
            return False
        age = robot_ms - self.last_imu_ms
        return 0 <= age <= self.imu_max_age_ms

    def current_state(self, robot_ms: int) -> str:
        if not self.is_imu_fresh(robot_ms):
            return "recovering"
        if self.posture != "stable" or self.stable_since_ms is None:
            return "recovering"
        stable_ms = robot_ms - self.stable_since_ms
        if stable_ms < 0:
            return "recovering"
        gate = decide(self.posture, stable_ms, self.recovering)
        return "ready" if gate == "ready" else "recovering"

    def evaluate_request(self, req: dict[str, Any], robot_ms: int, safety_reason: str | None = None) -> tuple[dict[str, Any], tuple[str, int, int] | None]:
        """Validate a protocol `request` message and produce an `ack` + optional action."""
        req_id = req.get("id", "")
        req_session = str(req.get("session", ""))
        frame_id = req.get("frame_id")
        max_age_ms = req.get("max_age_ms", 200)
        intent = req.get("intent")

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

        if type(robot_ms) is not int or robot_ms < 0:
            return make_ack("rejected", "invalid_robot_clock", at_ms=0), None

        if type(req_id) is not str or not req_id or len(req_id) > 128:
            return make_ack("rejected", "missing_request_id"), None

        if req_session != self.session:
            return make_ack("rejected", "session_mismatch"), None

        # Deduplication: repeated request IDs return cached ack and never re-execute
        if req_id in self._seen_requests:
            cached = dict(self._seen_requests[req_id])
            cached["duplicate"] = True
            return cached, None

        if type(intent) is not str or intent not in self.intent_map:
            ack = make_ack("rejected", "unknown_intent")
            self._seen_requests[req_id] = ack
            return ack, None

        if type(frame_id) is not int or frame_id not in self._frames:
            ack = make_ack("rejected", "unknown_frame")
            self._seen_requests[req_id] = ack
            return ack, None

        if not _is_valid_number(max_age_ms) or float(max_age_ms) < 0.0:
            ack = make_ack("rejected", "invalid_max_age_ms")
            self._seen_requests[req_id] = ack
            return ack, None

        age_ms = robot_ms - self._frames[frame_id]
        if age_ms < 0:
            ack = make_ack("rejected", f"future_observation:{age_ms}ms<0")
            self._seen_requests[req_id] = ack
            return ack, None
        if age_ms > min(float(max_age_ms), 300):
            ack = make_ack("rejected", f"stale_observation:{age_ms}ms>{max_age_ms}ms")
            self._seen_requests[req_id] = ack
            return ack, None

        if safety_reason:
            ack = make_ack("rejected", safety_reason)
            self._seen_requests[req_id] = ack
            return ack, None

        if not self.is_imu_fresh(robot_ms):
            ack = make_ack("rejected", "imu_unavailable_or_stale")
            self._seen_requests[req_id] = ack
            return ack, None

        if self.current_state(robot_ms) != "ready":
            ack = make_ack("rejected", "robot_recovering")
            self._seen_requests[req_id] = ack
            return ack, None

        if self._active_request_id is not None:
            ack = make_ack("rejected", "action_busy")
            self._seen_requests[req_id] = ack
            return ack, None

        action_spec = self.intent_map[intent]
        ack = make_ack("accepted")
        self._seen_requests[req_id] = ack
        self._active_request_id = req_id
        self._active_until_ms = robot_ms + action_spec[2]
        return ack, action_spec

    @property
    def active_request_id(self) -> str | None:
        return self._active_request_id

    def interrupt_active(self, reason: str, robot_ms: int) -> dict[str, Any] | None:
        """Preempt currently running request (e.g., on fall) and record `interrupted` ACK."""
        if self._active_request_id is None:
            return None
        req_id = self._active_request_id
        self._active_request_id = None
        self._active_until_ms = 0
        ack = {
            "v": 1,
            "session": self.session,
            "type": "ack",
            "id": req_id,
            "robot_ms": robot_ms,
            "status": "interrupted",
            "reason": reason,
        }
        self._seen_requests[req_id] = ack
        return ack

    def fail_active(self, req_id: str, reason: str, robot_ms: int) -> dict[str, Any]:
        """Mark an accepted request as `interrupted` when underlying player execution fails."""
        if self._active_request_id == req_id:
            self._active_request_id = None
            self._active_until_ms = 0
        ack = {
            "v": 1,
            "session": self.session,
            "type": "ack",
            "id": req_id,
            "robot_ms": robot_ms,
            "status": "interrupted",
            "reason": reason,
        }
        self._seen_requests[req_id] = ack
        return ack

    def complete_active(self, req_id: str, robot_ms: int) -> dict[str, Any] | None:
        """Complete `req_id` ONLY if it was not already preempted/interrupted."""
        if self._active_request_id != req_id:
            return None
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
    verified = validate_action_table()
    print(f"Verified {len(verified)} unique .d6a files across {len(INTENT_TO_ACTION)} intents")
    print("decide(stable, 200, True) ->", decide("stable", 200, True))
    print("decide(stable, 700, True) ->", decide("stable", 700, True))
    arbiter = MotionArbiter(session="demo", require_imu=True)
    # Feed continuous fresh upright IMU samples (gap <= 500ms) across >=600ms so arbiter reaches ready
    arbiter.update_imu(9.8, 0.0, 0.0, robot_ms=0)
    arbiter.update_imu(9.8, 0.0, 0.0, robot_ms=300)
    arbiter.update_imu(9.8, 0.0, 0.0, robot_ms=650)
    arbiter.record_observation(frame_id=1, capture_ms=650, state="ready")
    ack_ok, action = arbiter.evaluate_request(
        {"v": 1, "session": "demo", "type": "request", "id": "r1", "frame_id": 1, "max_age_ms": 200, "intent": "hold"},
        robot_ms=670,
    )
    print("accept:", ack_ok, "action:", action)
