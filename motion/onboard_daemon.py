"""Onboard TonyPi motion chassis daemon: IMU fall guard + MotionArbiter + TCP+JSONL server.

Runs either:
  1. On real TonyPi Raspberry Pi (`python3 motion/onboard_daemon.py --host 0.0.0.0 --port 9090`)
     using Hiwonder SDK (`Board.get_imu()` + `ActionGroupControl.runActionGroup`)
  2. Offline in simulation mode (`python motion/onboard_daemon.py --sim --self-test`)
     with zero hardware dependencies.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion.combat_arbiter import MotionArbiter
from transport.protocol import JsonlSocket, PROTOCOL_VERSION


class OnboardMotionDaemon:
    """Real/simulated onboard robot chassis running IMU recovery + TCP+JSONL arbitration."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9090,
        sim: bool = True,
        action_executor: Callable[[str, int], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.sim = sim
        self.arbiter = MotionArbiter(session="boot")
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._t0 = time.monotonic()
        self._server_sock: socket.socket | None = None
        self._imu_thread: threading.Thread | None = None
        self._srv_thread: threading.Thread | None = None
        self._board = None
        self._agc = None
        self._executor = action_executor or self._default_execute
        self.executed_log: list[tuple[str, int]] = []

        if not sim:
            import hiwonder.ActionGroupControl as AGC
            import hiwonder.ros_robot_controller_sdk as rrc

            self._board = rrc.Board()
            self._board.enable_reception()
            self._agc = AGC

    def robot_ms(self) -> int:
        return int((time.monotonic() - self._t0) * 1000)

    def _default_execute(self, action_name: str, times: int) -> None:
        self.executed_log.append((action_name, times))
        if not self.sim and self._agc is not None:
            self._agc.runActionGroup(action_name, times=times)

    def _imu_loop(self) -> None:
        while not self._stop.is_set():
            if not self.sim and self._board is not None:
                try:
                    accel = self._board.get_imu()
                    if accel and len(accel) >= 3:
                        with self._lock:
                            recovery = self.arbiter.update_imu(accel[0], accel[1], accel[2], self.robot_ms())
                        if recovery:
                            self._default_execute(recovery, 1)
                            self._default_execute("stand", 1)
                except Exception:
                    pass
            self._stop.wait(0.1)

    def start(self) -> int:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(4)
        srv.settimeout(0.2)
        self._server_sock = srv
        self.port = srv.getsockname()[1]
        self._imu_thread = threading.Thread(target=self._imu_loop, daemon=True)
        self._imu_thread.start()
        self._srv_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._srv_thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
        if self._srv_thread is not None:
            self._srv_thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._serve_client(JsonlSocket(conn, timeout=2.0))

    def _serve_client(self, link: JsonlSocket) -> None:
        try:
            while not self._stop.is_set():
                try:
                    msg = link.recv()
                except socket.timeout:
                    continue
                if msg is None:
                    break
                mtype = msg["type"]
                if mtype == "hello":
                    with self._lock:
                        self.arbiter.reset_session(str(msg.get("session", "live")))
                    link.send({"v": PROTOCOL_VERSION, "session": self.arbiter.session, "type": "hello", "role": "robot"})
                elif mtype == "observation":
                    with self._lock:
                        self.arbiter.record_observation(
                            int(msg["frame_id"]),
                            int(msg["capture_ms"]),
                            str(msg.get("state", "ready")),
                        )
                elif mtype == "request":
                    now_ms = int(msg.get("sim_robot_ms", self.robot_ms())) if self.sim else self.robot_ms()
                    with self._lock:
                        ack, action_spec = self.arbiter.evaluate_request(msg, robot_ms=now_ms)
                    link.send(ack)
                    if action_spec is not None:
                        action_name, repeat, duration_ms = action_spec
                        self._executor(action_name, repeat)
                        done_ms = (now_ms + duration_ms) if self.sim else self.robot_ms()
                        with self._lock:
                            done_ack = self.arbiter.complete_active(str(msg["id"]), robot_ms=done_ms)
                        link.send(done_ack)
        finally:
            link.close()


def run_offline_self_test() -> dict[str, Any]:
    """Verify IMU fall-recovery reflex + daemon arbitration without hardware."""
    daemon = OnboardMotionDaemon(host="127.0.0.1", port=0, sim=True)
    # Simulate 5 consecutive back-fall IMU readings (ax=0, az=-9.8 -> 180 deg > 160 deg)
    recovery_action = None
    for i in range(5):
        recovery_action = daemon.arbiter.update_imu(0.0, 0.0, -9.8, robot_ms=i * 100)
    assert recovery_action == "stand_up_back", recovery_action
    assert daemon.arbiter.current_state(500) == "recovering"

    # Simulate upright recovery, still within 600ms CoG hold
    daemon.arbiter.update_imu(9.8, 0.0, 0.0, robot_ms=600)
    assert daemon.arbiter.current_state(900) == "recovering"

    # After 600ms stable upright -> ready again
    daemon.arbiter.update_imu(9.8, 0.0, 0.0, robot_ms=1250)
    assert daemon.arbiter.current_state(1250) == "ready"
    return {"onboard_daemon_self_test": "PASS", "triggered_recovery": recovery_action, "ready_after_ms": 1250}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--sim", action="store_true", help="Run without Hiwonder hardware SDK")
    parser.add_argument("--self-test", action="store_true", help="Run offline IMU & recovery self-test")
    args = parser.parse_args()

    if args.self_test:
        print(json.dumps(run_offline_self_test(), ensure_ascii=False))
    else:
        daemon = OnboardMotionDaemon(host=args.host, port=args.port, sim=args.sim)
        port = daemon.start()
        print(f"OnboardMotionDaemon listening on {args.host}:{port} (sim={args.sim})")
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            daemon.stop()
