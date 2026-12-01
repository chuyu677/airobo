"""Run a bounded decision loop against a local simulated robot.

From repository root: python agent/live.py
"""

import argparse
import json
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "transport"))
from loopback import RobotEndpoint, receive, send, serve
from decision import DecisionAdapter, MatchState
from model_contract import HTTPDecisionModel


SCENARIO = [
    {"state": "ready", "target": {"visible": True, "offset_px": -80, "distance_m": .6}},
    {"state": "ready", "target": {"visible": True, "offset_px": 0, "distance_m": .6}},
    {"state": "ready", "target": {"visible": True, "offset_px": 0, "distance_m": .2}},
    {"state": "recovering", "target": {"visible": True, "offset_px": 0, "distance_m": .2}},
]


def run(host, port, max_age_ms=200, log_path=None, model=None, focal_px=None, action_timeout_s=30):
    state = MatchState(focal_px=focal_px)
    decision = DecisionAdapter(model=model)
    log = []
    with socket.create_connection((host, port), timeout=3) as conn:
        conn.settimeout(3)
        with conn.makefile("rwb") as stream:
            while True:
                observation = receive(stream)
                if observation is None:
                    break
                state.update(observation)
                decision_start = time.perf_counter_ns()
                intent = decision.decide(state)
                decision_ms = (time.perf_counter_ns() - decision_start) / 1_000_000
                request = {"v": 1, "session": state.session, "type": "request",
                           "id": uuid.uuid4().hex, "frame_id": state.last_frame,
                           "max_age_ms": max_age_ms, "intent": intent}
                state.pending = request
                sent_at = time.perf_counter_ns()
                send(stream, request)
                first = receive(stream)
                if first is None:
                    raise ConnectionError("missing acknowledgment")
                state.acknowledge(first)
                accepted_at = time.perf_counter_ns()
                final = first
                if first["status"] == "accepted":
                    conn.settimeout(action_timeout_s)
                    try:
                        final = receive(stream)
                    finally:
                        conn.settimeout(3)
                    if final is None:
                        raise ConnectionError("missing completion acknowledgment")
                    state.acknowledge(final)
                record = {"frame_id": state.last_frame, "summary": state.summary(),
                          "intent": intent, "status": final["status"],
                          "decision_latency_ms": round(decision_ms, 6),
                          "model_error": decision.metrics[-1]["error"] if model and decision.metrics else None,
                          "accept_latency_ms": round((accepted_at - sent_at) / 1_000_000, 6),
                          "total_latency_ms": round((time.perf_counter_ns() - sent_at) / 1_000_000, 6),
                          "robot_observation_age_ms": first["robot_ms"] - observation["capture_ms"]}
                log.append(record)
                print(json.dumps(record, ensure_ascii=False, sort_keys=True))
    if log_path is not None:
        Path(log_path).write_text(
            "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in log),
            encoding="utf-8",
        )
    return log


def demo(model=None, focal_px=None):
    ready = threading.Event()
    ports = []
    actions = []
    endpoint = RobotEndpoint(executor=actions.append)
    worker = threading.Thread(target=serve,
                              args=("127.0.0.1", 0, endpoint, ready, ports, SCENARIO),
                              daemon=True)
    worker.start()
    if not ready.wait(3):
        raise RuntimeError("simulated robot did not start")
    log = run("127.0.0.1", ports[0], model=model, focal_px=focal_px)
    if model is None:
        assert actions == ["turn_left", "approach", "attack", "hold"], actions
    assert len(log) == len(SCENARIO)
    return log


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=None, help="connect to existing robot endpoint")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log", type=Path, help="write JSONL results")
    parser.add_argument("--model-url", help="POST JSON gateway returning an intent")
    parser.add_argument("--model-token-env", help="environment variable holding gateway token")
    parser.add_argument("--focal-px", type=float, help="calibrated camera focal length")
    parser.add_argument("--action-timeout", type=float, default=30, help="action completion deadline in seconds")
    args = parser.parse_args()
    model = HTTPDecisionModel(args.model_url, args.model_token_env) if args.model_url else None
    if args.host is None:
        result = demo(model=model, focal_px=args.focal_px)
        if args.log:
            args.log.write_text(
                "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in result),
                encoding="utf-8",
            )
    else:
        run(args.host, args.port, log_path=args.log, model=model, focal_px=args.focal_px,
            action_timeout_s=args.action_timeout)
