"""Local JSONL/TCP protocol demo. Run `python transport/loopback.py demo`."""

import argparse
import json
import socket
import threading
import time
import uuid

MAX_LINE = 16384
INTENTS = {"hold", "search", "turn_left", "turn_right", "approach", "attack"}


def send(stream, message):
    data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > MAX_LINE:
        raise ValueError("message too large")
    stream.write(data)
    stream.flush()


def receive(stream):
    data = stream.readline(MAX_LINE + 1)
    if not data:
        return None
    if len(data) > MAX_LINE or not data.endswith(b"\n"):
        raise ValueError("message too large or unterminated")
    message = json.loads(data)
    if not isinstance(message, dict) or message.get("v") != 1:
        raise ValueError("invalid protocol version")
    return message


class RobotEndpoint:
    def __init__(self, executor=None, clock=None):
        self.executor = executor or (lambda intent: None)
        self.clock = clock or (lambda: time.monotonic_ns() // 1_000_000)
        self.session = uuid.uuid4().hex
        self.frames = {}
        self.results = {}
        self.next_frame = 1
        self.latest = {}

    def new_session(self):
        self.session = uuid.uuid4().hex
        self.frames.clear()
        self.results.clear()
        self.next_frame = 1
        self.latest = {}

    def observe(self, state="ready", boundary="unknown", target=None):
        frame = self.next_frame
        self.next_frame += 1
        captured = self.clock()
        message = {"v": 1, "session": self.session, "type": "observation",
                   "frame_id": frame, "capture_ms": captured, "state": state,
                   "boundary": boundary}
        if target is not None:
            message["target"] = target
        self.latest = message
        self.frames[frame] = captured
        return message

    def handle(self, request):
        return list(self.handle_stream(request))

    def handle_stream(self, request):
        if request.get("v") != 1 or request.get("type") != "request":
            raise ValueError("expected v1 request")
        req_id = request.get("id")
        if not isinstance(req_id, str) or not req_id:
            raise ValueError("invalid request id")
        key = (request.get("session"), req_id)
        if key in self.results:
            yield from self.results[key]
            return
        now = self.clock()
        def ack(status, reason=None):
            result = {"v": 1, "session": self.session, "type": "ack",
                      "id": req_id, "robot_ms": self.clock(), "status": status}
            if reason:
                result["reason"] = reason
            return result
        if request.get("session") != self.session:
            replies = [ack("rejected", "wrong_session")]
        elif request.get("intent") not in INTENTS:
            replies = [ack("rejected", "unknown_intent")]
        elif type(request.get("max_age_ms")) is not int or request["max_age_ms"] < 0:
            replies = [ack("rejected", "invalid_age")]
        elif request.get("frame_id") not in self.frames:
            replies = [ack("rejected", "unknown_frame")]
        elif not 0 <= now - self.frames[request["frame_id"]] <= request["max_age_ms"]:
            replies = [ack("rejected", "stale_frame")]
        elif request.get("intent") != "hold" and (
            self.latest.get("state") != "ready" or self.latest.get("boundary") == "visible"
        ):
            replies = [ack("rejected", "unsafe_state")]
        else:
            replies = [ack("accepted")]
            self.results[key] = replies
            yield replies[0]
            try:
                self.executor(request["intent"])
                replies.append(ack("completed"))
            except Exception as exc:
                replies.append(ack("interrupted", type(exc).__name__))
            yield replies[-1]
            return
        self.results[key] = replies
        yield from replies


def serve(host="127.0.0.1", port=8765, endpoint=None, ready=None, bound_port=None,
          observations=None):
    endpoint = endpoint or RobotEndpoint()
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(1)
        if bound_port is not None:
            bound_port.append(listener.getsockname()[1])
        if ready:
            ready.set()
        while True:
            conn, _ = listener.accept()
            endpoint.new_session()
            with conn, conn.makefile("rwb") as stream:
                scenarios = iter(observations) if observations is not None else None
                def next_observation():
                    if scenarios is None:
                        return endpoint.observe()
                    try:
                        return endpoint.observe(**next(scenarios))
                    except StopIteration:
                        return None
                first = next_observation()
                if first is None:
                    continue
                send(stream, first)
                while True:
                    try:
                        request = receive(stream)
                    except (ValueError, json.JSONDecodeError):
                        break
                    if request is None:
                        break
                    for reply in endpoint.handle_stream(request):
                        send(stream, reply)
                    following = next_observation()
                    if following is None:
                        break
                    send(stream, following)


def client(host="127.0.0.1", port=8765, intent="hold"):
    with socket.create_connection((host, port), timeout=3) as conn:
        conn.settimeout(3)
        with conn.makefile("rwb") as stream:
            observation = receive(stream)
            request = {"v": 1, "session": observation["session"], "type": "request",
                       "id": uuid.uuid4().hex, "frame_id": observation["frame_id"],
                       "max_age_ms": 200, "intent": intent}
            send(stream, request)
            replies = [receive(stream)]
            if replies[0]["status"] == "accepted":
                replies.append(receive(stream))
            for message in [observation, request, *replies]:
                print(json.dumps(message, ensure_ascii=False, sort_keys=True))
            return replies


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["server", "client", "demo"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.mode == "server":
        serve(args.host, args.port)
    elif args.mode == "client":
        client(args.host, args.port)
    else:
        ready = threading.Event()
        bound_port = []
        thread = threading.Thread(target=serve, args=(args.host, 0, None, ready, bound_port), daemon=True)
        thread.start()
        if not ready.wait(3):
            parser.exit(1, "server could not start\n")
        client(args.host, bound_port[0])
