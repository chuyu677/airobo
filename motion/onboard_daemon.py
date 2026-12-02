"""Opt-in onboard action daemon with robot-stamped observations and serialized playback.

Uses the exact validated SQLite files and a shared timestamped IMU receiver.
Cancellation stops further frames; a command already sent to a servo may finish.
A completed ACK confirms command playback, not physical success or balance.
The existing transport.robot service remains a separate entry point/protocol.
"""

from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import uuid
from contextlib import closing
from collections import deque
from dataclasses import dataclass, field
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion.combat_arbiter import INTENT_TO_ACTION, MotionArbiter, validate_action_table, classify_imu_tilt
from transport.protocol import JsonlSocket, PROTOCOL_VERSION, ProtocolError, QueuedLink


@dataclass
class RequestToken:
    session: str
    request_id: str
    cancelled: threading.Event = field(default_factory=threading.Event)
    expires_ms: int | None = None


class OnboardMotionDaemon:
    """Real/simulated onboard robot chassis running IMU recovery + serialized player + TCP+JSONL."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9090,
        sim: bool = True,
        require_imu: bool = True,
        intent_map: dict[str, tuple[str, int, int]] | None = None,
        action_executor: Callable[[str, int, threading.Event], bool] | None = None,
        action_stopper: Callable[[], None] | None = None,
        vision=None,
        request_interval_s: float = .05,
        read_only: bool = False,
    ) -> None:
        self.read_only = read_only
        self.telemetry = None
        self.host = host
        self.port = port
        self.sim = sim
        self.vision = vision
        self.request_interval_s = max(.01, request_interval_s)
        self._active_token = None
        self._recovery_running = False
        self._recovery_worker = None
        self._async_recovery = False
        self._realtime_sim = False
        self._fault = None
        chosen_map = dict(intent_map) if intent_map is not None else dict(INTENT_TO_ACTION)
        self.action_paths = {} if read_only else validate_action_table(chosen_map)
        self.arbiter = MotionArbiter(session="boot", require_imu=require_imu, intent_map=chosen_map)

        self._state_lock = threading.Lock()
        self._player_lock = threading.Lock()
        self._stop = threading.Event()
        self._preempt_event = threading.Event()
        self._active_worker: threading.Thread | None = None
        self._active_link: JsonlSocket | None = None

        self._t0 = time.monotonic()
        self._sim_clock_ms: int | None = 0 if sim else None
        self._frame_seq = 0

        self._server_sock: socket.socket | None = None
        self._imu_thread: threading.Thread | None = None
        self._srv_thread: threading.Thread | None = None
        self._board = None
        self._imu = None

        if not sim:
            from motion.telemetry import RobotTelemetry
            self.telemetry = RobotTelemetry()
            self._board = self.telemetry.board
            self._imu = self.telemetry

        self._executor = action_executor or self._default_execute
        self._stopper = action_stopper or self._default_stop
        self.executed_log = deque(maxlen=256)

    def robot_ms(self) -> int:
        if self._sim_clock_ms is not None:
            return self._sim_clock_ms
        return int((time.monotonic() - self._t0) * 1000)

    def advance_sim_clock(self, target_ms: int) -> int:
        if not self.sim or self._realtime_sim:
            return self.robot_ms()
        if type(target_ms) is int and (self._sim_clock_ms is None or target_ms > self._sim_clock_ms):
            self._sim_clock_ms = target_ms
        return self.robot_ms()

    def record_local_observation(self, boundary: str = "unknown") -> dict[str, Any]:
        """Stamp an observation using the ROBOT'S OWN monotonic clock."""
        with self._state_lock:
            now_ms = self.robot_ms()
            self._frame_seq += 1
            fid = self._frame_seq
            # Rotate only while idle: old request IDs can never replay after eviction.
            if len(self.arbiter._seen_requests) >= 512 and self.arbiter.active_request_id is None:
                self.arbiter.reset_session(uuid.uuid4().hex)
            state = ("recovering" if self._recovery_running or self._fault
                     else self.arbiter.current_state(now_ms))
            self.arbiter.record_observation(fid, now_ms, state=state)
            observation = {
                "v": PROTOCOL_VERSION,
                "session": self.arbiter.session,
                "type": "observation",
                "frame_id": fid,
                "capture_ms": now_ms,
                "state": state,
                "boundary": boundary,
                "fault": self._fault,
            }
            observation["read_only"] = self.read_only
            if self.telemetry is not None:
                observation.update(self.telemetry.snapshot())
            if self.vision is None:
                observation.update(target=None, vision_status="not_configured")
            if self.vision is not None:
                observation.update(self.vision.snapshot())
            return observation

    def _default_stop(self) -> None:
        self._preempt_event.set()

    def _default_execute(self, action_name: str, times: int, preempt_event: threading.Event) -> bool:
        # Play the exact validated file, without importing the vendor singleton board.
        if self.read_only:
            return False
        path = self.action_paths.get(action_name)
        if path is None or not path.is_file():
            return False
        from motion.combat_arbiter import inspect_d6a_file
        names = (["back_start"] + [action_name] * times + ["back_end"]
                 if action_name == "back_fast" else [action_name] * times)
        rows = []
        for name in names:
            path = self.action_paths.get(name)
            if path is None:
                return False
            inspect_d6a_file(path)
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                rows.extend(db.execute('SELECT * FROM ActionGroup ORDER BY "Index"'))
        self.executed_log.append((action_name, times))
        for row in rows:
            if self._stop.is_set() or preempt_event.is_set():
                return False
            if not self.sim:
                if self._board is None:
                    return False
                if self.arbiter.require_imu and not self._sensor_fresh():
                    return False
                self._board.bus_servo_set_position(row[1] / 1000, list(enumerate(row[2:], 1)))
                deadline = time.monotonic() + row[1] / 1000
                while time.monotonic() < deadline:
                    if (self._stop.is_set() or preempt_event.wait(min(.02, max(0, deadline-time.monotonic())))
                            or (self.arbiter.require_imu and not self._sensor_fresh())):
                        return False
        return not self._stop.is_set() and not preempt_event.is_set()

    def _sensor_fresh(self) -> bool:
        sample = self._imu.sample if self._imu is not None else None
        return (sample is not None
                and 0 <= time.monotonic() - sample[0] <= self.arbiter.imu_max_age_ms / 1000
                and classify_imu_tilt(*sample[1])[0] != "unknown")

    def _safe_send(self, link: JsonlSocket | None, msg: dict[str, Any]) -> None:
        if link is None:
            return
        try:
            link.send(msg)
        except OSError:
            pass

    def handle_imu_sample(self, ax: Any, ay: Any, az: Any, at_ms: int | None = None) -> str | None:
        """Process one IMU reading; if fall confirmed, preempt active action & run recovery."""
        with self._state_lock:
            if at_ms is not None and self.sim:
                self.advance_sim_clock(at_ms)
            now_ms = self.robot_ms()
            recovery = self.arbiter.update_imu(ax, ay, az, now_ms)
            if self.read_only:
                return recovery
            if not recovery or self._recovery_running or self._fault:
                return None
            # Preempt any in-flight client request BEFORE running stand_up!
            self._recovery_running = True
            self._preempt_event.set()
            if self._active_token is not None:
                self._active_token.cancelled.set()
            interrupted_ack = self.arbiter.interrupt_active("preempted_by_fall_recovery", now_ms)
            link = self._active_link

            if interrupted_ack is not None:
                self._safe_send(link, interrupted_ack)
        self._stopper()
        if interrupted_ack is not None:
            self._safe_send(link, self.record_local_observation())
        if self._async_recovery:
            self._recovery_worker = threading.Thread(target=self._recover, args=(recovery,), daemon=True)
            self._recovery_worker.start()
        else:
            self._recover(recovery)
        return recovery

    def _recover(self, recovery):
        ok = False
        try:
            with self._player_lock:
                ok = (self._executor(recovery, 1, self._stop)
                      and self._executor("stand", 1, self._stop))
        except Exception:
            ok = False
        finally:
            with self._state_lock:
                self.arbiter.mark_imu_failure()
                self._recovery_running = False
                if not ok and not self._stop.is_set():
                    self._fault = "recovery_failed"
        # Never clear a cancelled request token, even after recovery succeeds.

    def _imu_loop(self) -> None:
        last_sample = None
        while not self._stop.is_set():
            if self.sim:
                self.handle_imu_sample(9.8, 0.0, 0.0)
                self._stop.wait(.02)
                continue
            sample = self._imu.sample if self._imu is not None else None
            try:
                if not self._sensor_fresh():
                    with self._state_lock:
                        self.arbiter.mark_imu_failure()
                    self._preempt_event.set()
                elif sample[0] != last_sample:
                    last_sample = sample[0]
                    self.handle_imu_sample(*sample[1])
            except Exception:
                with self._state_lock:
                    self.arbiter.mark_imu_failure()
                self._preempt_event.set()
            self._stop.wait(.02)

    def _run_request_worker(
        self,
        req_id: str,
        action_spec: tuple[str, int, int],
        start_ms: int,
        link: JsonlSocket,
        token=None,
    ) -> None:
        action_name, repeat, duration_ms = action_spec
        token = token or RequestToken(self.arbiter.session, req_id, self._preempt_event)
        ok = False
        try:
            with self._player_lock:
                with self._state_lock:
                    valid = (self.arbiter.session == token.session
                             and self.arbiter.active_request_id == req_id
                             and not token.cancelled.is_set()
                             and not self._recovery_running and not self._stop.is_set()
                             and self.arbiter.current_state(self.robot_ms()) == "ready"
                             and (token.expires_ms is None or self.robot_ms() <= token.expires_ms))
                if valid:
                    ok = bool(self._executor(action_name, repeat, token.cancelled))
        except Exception:
            ok = False

        with self._state_lock:
            if self.sim:
                self.advance_sim_clock(start_ms + duration_ms)
            done_ms = self.robot_ms()
            if self.arbiter.session != token.session or self.arbiter.active_request_id != req_id:
                # Already preempted and notified with `interrupted`; NEVER emit `completed`!
                ack = None
            elif not ok or token.cancelled.is_set():
                ack = self.arbiter.fail_active(req_id, "action_execution_failed", robot_ms=done_ms)
            else:
                ack = self.arbiter.complete_active(req_id, robot_ms=done_ms)
        if ack is not None:
            self._safe_send(link, ack)
            self._safe_send(link, self.record_local_observation())

    def start(self) -> int:
        self._async_recovery = True
        if self.sim:
            self._realtime_sim = True
            self._sim_clock_ms = None
        if self.vision is not None:
            self.vision.start()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(4)
        srv.settimeout(0.2)
        self._server_sock = srv
        self.port = srv.getsockname()[1]
        if self.arbiter.require_imu:
            self._imu_thread = threading.Thread(target=self._imu_loop, daemon=True)
            self._imu_thread.start()
        self._srv_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._srv_thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        self._preempt_event.set()
        self._stopper()
        if self._active_link is not None:
            self._active_link.close()
        if self.vision is not None:
            self.vision.close()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
        if self._srv_thread is not None:
            self._srv_thread.join(timeout=2.0)
        if self._imu_thread is not None:
            self._imu_thread.join(timeout=2.0)
        for worker in (self._active_worker, self._recovery_worker):
            if worker is not None:
                worker.join(timeout=2.0)
        if self.telemetry is not None:
            self.telemetry.close()

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._serve_client(QueuedLink(JsonlSocket(conn, timeout=.5)))
            except (OSError, ProtocolError):
                pass

    def _serve_client(self, link: JsonlSocket) -> None:
        with self._state_lock:
            self._active_link = link
            self.arbiter.reset_session(uuid.uuid4().hex)
        next_request_at = 0.0
        try:
            link.send(self.record_local_observation())
            while not self._stop.is_set():
                try:
                    msg = link.recv()
                except socket.timeout:
                    continue
                except ProtocolError as exc:
                    self._safe_send(
                        link,
                        {
                            "v": PROTOCOL_VERSION,
                            "session": self.arbiter.session,
                            "type": "ack",
                            "id": "protocol_error",
                            "robot_ms": self.robot_ms(),
                            "status": "rejected",
                            "reason": str(exc),
                        },
                    )
                    break
                if msg is None:
                    break

                mtype = msg["type"]
                if mtype == "hello":
                    link.send({"v": PROTOCOL_VERSION, "session": self.arbiter.session, "type": "hello", "role": "robot"})
                    link.send(self.record_local_observation())
                elif mtype == "observation":
                    # Live robot NEVER trusts client-supplied observation timestamps!
                    if not self.sim:
                        continue
                    with self._state_lock:
                        now_ms = self.robot_ms()
                        cap_ms = msg.get("capture_ms")
                        fid = msg.get("frame_id")
                        if type(fid) is int and type(cap_ms) is int and 0 <= cap_ms <= now_ms:
                            self.arbiter.record_observation(fid, cap_ms, str(msg.get("state", "ready")))
                elif mtype == "request":
                    if self._stop.wait(max(0, next_request_at - time.monotonic())):
                        break
                    next_request_at = time.monotonic() + self.request_interval_s
                    self._dispatch_request(msg, link)
        finally:
            self._preempt_event.set()
            if self._active_token is not None:
                self._active_token.cancelled.set()
            worker = self._active_worker
            if worker is not None and worker.is_alive():
                worker.join(timeout=2)
            with self._state_lock:
                if self._active_link is link:
                    self._active_link = None
            link.close()

    def _dispatch_request(self, msg, link):
        if self.read_only:
            link.send(dict(v=PROTOCOL_VERSION, type="ack", session=self.arbiter.session,
                           id=msg.get("id"), robot_ms=self.robot_ms(), status="rejected", reason="read_only"))
            link.send(self.record_local_observation())
            return
        with self._state_lock:
            now_ms = self.robot_ms()
            if len(self.arbiter._seen_requests) >= 512:
                # A slow action cannot let request history grow forever.
                link.close()
                raise ConnectionError("session request limit reached")
            busy = self._active_worker is not None and self._active_worker.is_alive()
            reason = None
            if self._recovery_running or self._fault or (busy and self.arbiter.active_request_id is None):
                reason = self._fault or "local_control"
            else:
                from agent.model_qwen import is_intent_safe_for_summary
                snapshot = self.vision.snapshot() if self.vision is not None else {}
                target = snapshot.get("target", {})
                summary = dict(self_state=self.arbiter.current_state(now_ms), boundary="unknown",
                               target_visible=target.get("visible"),
                               target_distance_m=target.get("distance_m"), pending_action=None)
                visual_intent = {"attack", "attack_shove", "approach", "turn_left", "turn_right"}
                intent = msg.get("intent")
                guarded_intent = "attack" if intent == "attack_shove" else intent
                if type(intent) is str and intent in visual_intent and not is_intent_safe_for_summary(guarded_intent, summary):
                    reason = "target_unavailable_or_unsafe"
            ack, action_spec = self.arbiter.evaluate_request(msg, now_ms, safety_reason=reason)
            link.send(ack)
            if action_spec is not None:
                token = RequestToken(self.arbiter.session, str(msg["id"]))
                token.expires_ms = self.arbiter._frames[msg["frame_id"]] + min(msg.get("max_age_ms", 200), 300)
                self._active_token = token
                self._preempt_event = token.cancelled
                worker = threading.Thread(target=self._run_request_worker,
                    args=(token.request_id, action_spec, now_ms, link, token), daemon=True)
                self._active_worker = worker
                worker.start()
        if action_spec is None and ack["status"] != "accepted":
            self._safe_send(link, self.record_local_observation())


def run_offline_self_test() -> dict[str, Any]:
    """Verify IMU fall-recovery reflex + missing/NaN IMU lock + startup `.d6a` checks."""
    daemon = OnboardMotionDaemon(host="127.0.0.1", port=0, sim=True, require_imu=True)
    # 0. Boot state without IMU must block motion
    assert daemon.arbiter.current_state(0) == "recovering"

    # 1. NaN IMU must NOT classify as stable
    daemon.handle_imu_sample(float("nan"), 0.0, 9.8, at_ms=50)
    assert daemon.arbiter.current_state(50) == "recovering"

    # 2. Simulate 5 consecutive back-fall IMU readings (ax=0, az=-9.8 -> 180 deg > 160 deg)
    recovery_action = None
    for i in range(5):
        recovery_action = daemon.handle_imu_sample(0.0, 0.0, -9.8, at_ms=100 + i * 100)
    assert recovery_action == "stand_up_back", recovery_action
    assert daemon.arbiter.current_state(550) == "recovering"

    # 3. Upright recovery requires continuous fresh samples >= 600ms
    daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=600)
    assert daemon.arbiter.current_state(900) == "recovering"
    daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=1000)
    daemon.handle_imu_sample(9.8, 0.0, 0.0, at_ms=1250)
    assert daemon.arbiter.current_state(1250) == "ready"
    return {
        "onboard_daemon_self_test": "PASS",
        "verified_actions": len(daemon.action_paths),
        "triggered_recovery": recovery_action,
        "ready_after_ms": 1250,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--read-only", action="store_true", help="Reject all motion; disable automatic recovery")
    parser.add_argument("--camera-only", action="store_true", help="Read camera without target detection; preview on localhost:8081")
    parser.add_argument("--sim", action="store_true", help="Run without Hiwonder hardware SDK")
    parser.add_argument("--self-test", action="store_true", help="Run offline IMU & recovery self-test")
    parser.add_argument("--vision-config", help="AprilTag JSON: tag_id, tag_size_m, calibration_npz, camera")
    parser.add_argument("--sim-target", action="store_true", help="synthetic visual target; requires --sim")
    args = parser.parse_args()
    if args.sim_target and not args.sim:
        parser.error("--sim-target requires --sim")
    if args.sim_target and args.vision_config:
        parser.error("choose real vision or synthetic vision, not both")

    if args.self_test:
        print(json.dumps(run_offline_self_test(), ensure_ascii=False))
    else:
        from vision.runtime import apriltag_vision, SimulatedVision
        visual = (apriltag_vision(args.vision_config) if args.vision_config else
                  SimulatedVision() if args.sim_target else None)
        if args.camera_only:
            if args.vision_config or args.sim or args.sim_target:
                parser.error("--camera-only requires hardware without other vision options")
            from vision.preview import CameraPreview
            visual = CameraPreview()
        daemon = OnboardMotionDaemon(host=args.host, port=args.port, sim=args.sim, vision=visual, read_only=args.read_only)
        port = daemon.start()
        print(f"OnboardMotionDaemon listening on {args.host}:{port} (sim={args.sim})")
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            daemon.stop()
