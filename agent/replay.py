"""Deterministic offline harness for the shared observation/request/ack protocol.

Run from the repository root: python agent/replay.py fixtures/session.jsonl
No robot SDK, network connection, model key, or third-party package is needed.
"""

import math
import argparse
import json
from pathlib import Path


INTENTS = {"hold", "search", "turn_left", "turn_right", "approach", "attack"}
STATUSES = {"accepted", "completed", "rejected", "interrupted"}


def choose_intent(observation):
    """Replaceable high-level policy; unknown or unsafe state defaults to hold."""
    if observation.get("state") != "ready" or observation.get("boundary") == "visible":
        return "hold"
    target = observation.get("target")
    if not isinstance(target, dict) or target.get("visible") is not True:
        return "hold"
    offset = target.get("offset_px")
    distance = target.get("distance_m")
    if not isinstance(offset, (int, float)) or isinstance(offset, bool) or not math.isfinite(offset):
        return "hold"
    if offset < -40:
        return "turn_left"
    if offset > 40:
        return "turn_right"
    if not isinstance(distance, (int, float)) or isinstance(distance, bool) or not math.isfinite(distance) or distance <= 0:
        return "hold"
    return "attack" if distance <= 0.25 else "approach"


class Replay:
    def __init__(self):
        self.frames = {}
        self.requests = {}
        self.results = []
        self.last_capture = {}

    def emit(self, event, verdict, detail=""):
        self.results.append({"type": event["type"], "session": event["session"],
                             "id": event.get("id"), "verdict": verdict, "detail": detail})

    def step(self, event):
        if event.get("v") != 1 or event.get("type") not in {"observation", "request", "ack"}:
            raise ValueError("unsupported protocol version or event type")
        session = event.get("session")
        if not isinstance(session, str) or not session:
            raise ValueError("missing session")
        kind = event["type"]
        if kind == "observation":
            frame, capture = event.get("frame_id"), event.get("capture_ms")
            if type(frame) is not int or frame < 0 or type(capture) is not int or capture < 0:
                raise ValueError("invalid observation frame or capture time")
            key = (session, frame)
            if key in self.frames or capture < self.last_capture.get(session, -1):
                raise ValueError("duplicate or out-of-order observation")
            self.frames[key] = event
            self.last_capture[session] = capture
            self.emit(event, "observed", choose_intent(event))
        elif kind == "request":
            req_id = event.get("id")
            if not isinstance(req_id, str) or not req_id:
                raise ValueError("missing request id")
            key = (session, req_id)
            if key in self.requests:
                self.emit(event, "duplicate", self.requests[key]["status"])
                return
            intent = event.get("intent")
            if intent not in INTENTS:
                raise ValueError("unregistered intent")
            frame = self.frames.get((session, event.get("frame_id")))
            if frame is None:
                self.emit(event, "rejected", "unknown_frame")
                return
            max_age = event.get("max_age_ms")
            if type(max_age) is not int or max_age < 0:
                raise ValueError("invalid max_age_ms")
            self.requests[key] = {"frame": frame, "max_age": max_age,
                                  "intent": intent, "status": "pending"}
            self.emit(event, "queued", intent)
        else:
            req_id, status, robot_ms = event.get("id"), event.get("status"), event.get("robot_ms")
            if status not in STATUSES or type(robot_ms) is not int or robot_ms < 0:
                raise ValueError("invalid acknowledgment")
            request = self.requests.get((session, req_id))
            if request is None:
                raise ValueError("acknowledgment for unknown request")
            age = robot_ms - request["frame"]["capture_ms"]
            if request["status"] == "pending":
                if age < 0 or age > request["max_age"]:
                    if status != "rejected":
                        raise ValueError("stale request must be rejected by robot")
                    request["status"] = "rejected"
                elif status not in {"accepted", "rejected"}:
                    raise ValueError("first acknowledgment must accept or reject")
                else:
                    request["status"] = status
            elif request["status"] == "accepted" and status in {"completed", "interrupted"}:
                request["status"] = status
            elif request["status"] != status:
                raise ValueError("invalid acknowledgment transition")
            if status in {"rejected", "interrupted"} and not event.get("reason"):
                raise ValueError("rejected/interrupted acknowledgment needs reason")
            self.emit(event, status, event.get("reason", ""))


def run(path):
    replay = Replay()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            replay.step(json.loads(line))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{path}:{line_number}: {exc}") from exc
    for result in replay.results:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return replay


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="time-ordered JSONL replay")
    args = parser.parse_args()
    try:
        run(args.events)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
