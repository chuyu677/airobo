"""Regression unit tests reproducing all P1-P3 review cases for motion & protocol."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion.combat_arbiter import (
    INTENT_TO_ACTION,
    MotionArbiter,
    classify_imu_tilt,
    validate_action_table,
)
from motion.onboard_daemon import OnboardMotionDaemon
from transport.protocol import ProtocolError, decode_message, encode_message


class _FakeLink:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)


class TestArbiterAndDaemonP1Fixes(unittest.TestCase):
    def test_p1_6_all_mapped_actions_exist_and_missing_file_fails_startup(self) -> None:
        resolved = validate_action_table(INTENT_TO_ACTION)
        self.assertIn("combat_opening_rush", resolved)
        self.assertIn("combat_upright_shove", resolved)
        self.assertIn("combat_retreat_guard", resolved)

        bad_map = dict(INTENT_TO_ACTION, ghost=("nonexistent_ghost_move", 1, 500))
        with self.assertRaises(FileNotFoundError):
            validate_action_table(bad_map)

    def test_p1_4_missing_nan_and_stale_imu_block_motion_until_fresh_recovery(self) -> None:
        arb = MotionArbiter(session="s1", require_imu=True)
        arb.record_observation(frame_id=1, capture_ms=100)

        # 1. Never received any IMU sample -> must reject movement
        ack_no_imu, spec = arb.evaluate_request(
            {"v": 1, "session": "s1", "type": "request", "id": "r_no_imu", "frame_id": 1, "max_age_ms": 200, "intent": "approach"},
            robot_ms=120,
        )
        self.assertIsNone(spec)
        self.assertEqual(ack_no_imu["status"], "rejected")
        self.assertEqual(ack_no_imu["reason"], "imu_unavailable_or_stale")

        # 2. NaN / Inf / bool / zero-vector must NOT classify as stable
        for bad in ((float("nan"), 0.0, 9.8), (9.8, float("inf"), 0.0), (0.0, 0.0, 0.0), (True, 0.0, 9.8)):
            label, angle = classify_imu_tilt(*bad)
            self.assertEqual(label, "unknown")
            self.assertIsNone(angle)

        arb.update_imu(float("nan"), 0.0, 0.0, robot_ms=150)
        self.assertEqual(arb.current_state(150), "recovering")

        # 3. Single upright IMU sample is still recovering (< 600ms window)
        arb.update_imu(9.8, 0.0, 0.0, robot_ms=200)
        arb.record_observation(frame_id=2, capture_ms=200)
        ack_early, _ = arb.evaluate_request(
            {"v": 1, "session": "s1", "type": "request", "id": "r_early", "frame_id": 2, "max_age_ms": 200, "intent": "approach"},
            robot_ms=250,
        )
        self.assertEqual(ack_early["status"], "rejected")
        self.assertEqual(ack_early["reason"], "robot_recovering")

        # 4. Continuous fresh upright samples >= 600ms -> ready!
        arb.update_imu(9.8, 0.0, 0.0, robot_ms=600)
        arb.update_imu(9.8, 0.0, 0.0, robot_ms=850)
        arb.record_observation(frame_id=3, capture_ms=850)
        ack_ok, spec_ok = arb.evaluate_request(
            {"v": 1, "session": "s1", "type": "request", "id": "r_ok", "frame_id": 3, "max_age_ms": 200, "intent": "approach"},
            robot_ms=870,
        )
        self.assertEqual(ack_ok["status"], "accepted")
        self.assertIsNotNone(spec_ok)
        arb.complete_active("r_ok", robot_ms=1420)

        # 5. Stale IMU (gap > 500ms) locks motion again
        arb.record_observation(frame_id=4, capture_ms=1500)
        ack_stale_imu, _ = arb.evaluate_request(
            {"v": 1, "session": "s1", "type": "request", "id": "r_stale_imu", "frame_id": 4, "max_age_ms": 200, "intent": "hold"},
            robot_ms=1550,
        )
        self.assertEqual(ack_stale_imu["status"], "rejected")
        self.assertEqual(ack_stale_imu["reason"], "imu_unavailable_or_stale")

    def test_p1_5_future_capture_ms_rejected_with_negative_age(self) -> None:
        arb = MotionArbiter(session="s1", require_imu=False)
        arb.record_observation(frame_id=1, capture_ms=999999)
        ack, spec = arb.evaluate_request(
            {"v": 1, "session": "s1", "type": "request", "id": "r_future", "frame_id": 1, "max_age_ms": 200, "intent": "hold"},
            robot_ms=1000,
        )
        self.assertIsNone(spec)
        self.assertEqual(ack["status"], "rejected")
        self.assertIn("future_observation", ack["reason"])

    def test_p1_3_fall_recovery_preempts_active_action_serially_and_emits_interrupted(self) -> None:
        events: list[str] = []
        started = threading.Event()
        stop_called = threading.Event()

        def fake_stop() -> None:
            events.append("stop_called")
            stop_called.set()

        def fake_exec(name: str, times: int, preempt_ev: threading.Event) -> bool:
            events.append(f"start:{name}")
            if name == "go_forward_one_step":
                started.set()
                # Wait until preempted by stop_called
                stop_called.wait(timeout=1.5)
                time.sleep(0.03)
                events.append(f"exit:{name}")
                return False
            events.append(f"exit:{name}")
            return True

        daemon = OnboardMotionDaemon(
            sim=True,
            require_imu=True,
            action_executor=fake_exec,
            action_stopper=fake_stop,
        )
        daemon.arbiter.reset_session("live")
        daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=0)
        daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=300)
        daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=650)
        obs = daemon.record_local_observation()

        fake_link = _FakeLink()
        daemon._active_link = fake_link  # type: ignore[assignment]
        req = {
            "v": 1,
            "session": "live",
            "type": "request",
            "id": "req_walk",
            "frame_id": obs["frame_id"],
            "max_age_ms": 200,
            "intent": "approach",
        }
        with daemon._state_lock:
            ack, spec = daemon.arbiter.evaluate_request(req, robot_ms=daemon.robot_ms())
        self.assertEqual(ack["status"], "accepted")
        assert spec is not None
        worker = threading.Thread(
            target=daemon._run_request_worker,
            args=("req_walk", spec, daemon.robot_ms(), fake_link),  # type: ignore[arg-type]
            daemon=True,
        )
        daemon._active_worker = worker
        worker.start()
        self.assertTrue(started.wait(timeout=1.0))

        # Trigger 5 back-fall IMU samples while `go_forward_one_step` is mid-execution!
        recovery = None
        for i in range(5):
            recovery = daemon.handle_imu_sample(0.0, 0.0, -9.8, at_ms=700 + i * 20)
        self.assertEqual(recovery, "stand_up_back")
        worker.join(timeout=1.0)

        # Verify strict serialization: walk MUST exit BEFORE stand_up_back starts!
        self.assertLess(events.index("exit:go_forward_one_step"), events.index("start:stand_up_back"))
        # Verify client received `interrupted` and NEVER `completed`!
        statuses = [m["status"] for m in fake_link.sent if m["type"] == "ack"]
        self.assertEqual(statuses, ["interrupted"])
        self.assertEqual(fake_link.sent[0]["id"], "req_walk")

    def test_p1_6_player_failure_emits_interrupted_not_completed(self) -> None:
        daemon = OnboardMotionDaemon(
            sim=True,
            require_imu=False,
            action_executor=lambda _n, _t, _ev: False,
        )
        daemon.arbiter.reset_session("s_fail")
        obs = daemon.record_local_observation()
        fake_link = _FakeLink()
        req = {
            "v": 1,
            "session": "s_fail",
            "type": "request",
            "id": "r_fail",
            "frame_id": obs["frame_id"],
            "max_age_ms": 200,
            "intent": "attack",
        }
        ack, spec = daemon.arbiter.evaluate_request(req, robot_ms=daemon.robot_ms())
        self.assertEqual(ack["status"], "accepted")
        assert spec is not None
        daemon._run_request_worker("r_fail", spec, daemon.robot_ms(), fake_link)  # type: ignore[arg-type]
        self.assertEqual([m["status"] for m in fake_link.sent if m["type"] == "ack"], ["interrupted"])
        self.assertEqual(fake_link.sent[0]["reason"], "action_execution_failed")

    def test_protocol_rejects_bool_version_and_nan(self) -> None:
        with self.assertRaises(ProtocolError):
            encode_message({"v": True, "type": "hello"})
        with self.assertRaises(ProtocolError):
            decode_message(b'{"v": true, "type": "hello"}')
        with self.assertRaises(ProtocolError):
            decode_message(b'{"v": 1, "type": "ack", "robot_ms": NaN}')


if __name__ == "__main__":
    unittest.main()
