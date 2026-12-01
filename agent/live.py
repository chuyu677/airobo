"""PC action loop: python -m agent.live --host ROBOT --port 9090.

Without --host, run the four-round offline demo. No hardware or API key required.
"""
import argparse
from collections import deque
from contextlib import nullcontext
import json
from pathlib import Path
import socket
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from agent.decision import DecisionAdapter, MatchState
from agent.model_contract import HTTPDecisionModel
from agent.model_qwen import AsyncDecisionCache, QwenVLDecisionModel
from agent.model_gpt6_astra import GPT6AstraDecisionModel
from transport.loopback import RobotEndpoint, serve
from transport.protocol import JsonlSocket, ProtocolError

SCENARIO = [
    {"state": "ready", "target": {"visible": True, "offset_px": -80, "distance_m": .6}},
    {"state": "ready", "target": {"visible": True, "offset_px": 0, "distance_m": .6}},
    {"state": "ready", "target": {"visible": True, "offset_px": 0, "distance_m": .2}},
    {"state": "recovering", "target": {"visible": True, "offset_px": 0, "distance_m": .2}},
]


def make_model(provider="fixed", model=None, base_url=None, token_env=None,
               timeout_s=3, cache_age_s=1.5, interval_s=.8):
    if provider == "fixed":
        return None
    if provider == "qwen":
        inner = QwenVLDecisionModel(model=model, base_url=base_url,
            token_env=token_env or "DASHSCOPE_API_KEY", timeout_s=timeout_s)
    elif provider == "openai":
        if not model:
            raise ValueError("--provider openai requires --model (an API model available to your account)")
        inner = GPT6AstraDecisionModel(model=model, base_url=base_url,
            token_env=token_env or "OPENAI_API_KEY", timeout_s=timeout_s)
    elif provider == "gateway":
        if not base_url:
            raise ValueError("gateway requires --model-url")
        inner = HTTPDecisionModel(base_url, token_env, timeout_s=timeout_s)
    else:
        raise ValueError("unknown model provider")
    return AsyncDecisionCache(inner, min_interval_s=interval_s, max_cache_age_s=cache_age_s)


def run(host, port, max_age_ms=200, log_path=None, model=None, focal_px=None,
        action_timeout_s=30, reconnect=False, reconnect_delay_s=.5, interval_s=.1,
        samples=0, stop=None, connection_timeout_s=3):
    if min(action_timeout_s, interval_s, reconnect_delay_s, connection_timeout_s) <= 0:
        raise ValueError("timeouts and intervals must be positive")
    stop = stop or threading.Event()
    records = deque(maxlen=256)
    count = 0
    if log_path is not None:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    output_context = open(log_path, "a", encoding="utf-8") if log_path else nullcontext()

    def invalidate():
        if hasattr(model, "invalidate"):
            model.invalidate()

    with output_context as output:
        def log(row):
            if output:
                output.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                output.flush()

        while not stop.is_set() and (not samples or count < samples):
            link = None
            state = MatchState(focal_px=focal_px)
            decision = DecisionAdapter(model=model)
            invalidate()
            try:
                sock = socket.create_connection((host, port), timeout=connection_timeout_s)
                link = JsonlSocket(sock, timeout=connection_timeout_s)
                log({"event": "connected", "pc_time_s": time.monotonic()})
                next_round = time.monotonic()
                next_observation = None
                while not stop.is_set() and (not samples or count < samples):
                    if stop.wait(max(0, next_round - time.monotonic())):
                        break
                    started = time.monotonic()
                    next_round = started + interval_s
                    obs = next_observation or link.recv()
                    next_observation = None
                    if obs is None:
                        raise ConnectionError("robot disconnected")
                    old_session = state.session
                    state.update(obs)
                    if old_session != state.session or obs.get("state") != "ready" or obs.get("boundary") == "visible":
                        invalidate()
                    t = time.perf_counter()
                    intent = decision.decide(state)
                    decision_ms = (time.perf_counter() - t) * 1000
                    request = dict(v=1, type="request", session=state.session, id=uuid.uuid4().hex,
                                   frame_id=state.last_frame, max_age_ms=max_age_ms, intent=intent)
                    state.pending = request
                    sent = time.perf_counter()
                    link.send(request)
                    first = final = None
                    deadline = time.monotonic() + connection_timeout_s
                    while final is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("action acknowledgment deadline exceeded")
                        sock.settimeout(remaining)
                        message = link.recv()
                        if message is None:
                            raise ConnectionError("missing acknowledgment")
                        if message.get("type") == "observation":
                            next_observation = message
                            continue
                        state.acknowledge(message)
                        if first is None:
                            first = message
                            accepted_at = time.perf_counter()
                            if message["status"] == "accepted":
                                deadline = time.monotonic() + action_timeout_s
                                if intent != "hold":
                                    invalidate()
                        if message["status"] != "accepted":
                            final = message
                    sock.settimeout(connection_timeout_s)
                    row = dict(frame_id=state.last_frame, session=state.session,
                               request_id=request["id"], summary=state.summary(), intent=intent,
                               status=final["status"], reason=final.get("reason"),
                               decision_latency_ms=round(decision_ms, 3),
                               model_error=decision.metrics[-1]["error"] if decision.metrics else None,
                               accept_latency_ms=round((accepted_at-sent)*1000, 3),
                               total_latency_ms=round((time.perf_counter()-sent)*1000, 3),
                               robot_observation_age_ms=first["robot_ms"]-obs["capture_ms"])
                    if hasattr(model, "diagnostics"):
                        row["model"] = model.diagnostics
                    records.append(row)
                    count += 1
                    log(row)
                    print(json.dumps(row, ensure_ascii=False), flush=True)
            except (OSError, ValueError, KeyError, TypeError, ProtocolError) as exc:
                log({"event": "disconnected", "error": type(exc).__name__,
                     "detail": str(exc), "session": state.session})
                invalidate()
                if not reconnect:
                    if isinstance(exc, ConnectionError) and str(exc) == "robot disconnected":
                        break
                    raise
                if link is not None:
                    link.close()
                    link = None
                stop.wait(reconnect_delay_s)
            finally:
                if link is not None:
                    link.close()
    return list(records)


def demo(model=None, focal_px=None):
    ready, ports, actions = threading.Event(), [], []
    endpoint = RobotEndpoint(executor=actions.append)
    threading.Thread(target=serve, args=("127.0.0.1", 0, endpoint, ready, ports, SCENARIO), daemon=True).start()
    if not ready.wait(3):
        raise RuntimeError("simulated robot did not start")
    result = run("127.0.0.1", ports[0], model=model, focal_px=focal_px, samples=4)
    if model is None:
        assert actions == ["turn_left", "approach", "attack", "hold"], actions
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--provider", choices=["fixed", "qwen", "openai", "gateway"], default="fixed")
    parser.add_argument("--model")
    parser.add_argument("--model-url", help="API base URL, or full gateway URL")
    parser.add_argument("--model-token-env")
    parser.add_argument("--model-timeout", type=float, default=3)
    parser.add_argument("--cache-age", type=float, default=1.5)
    parser.add_argument("--focal-px", type=float)
    parser.add_argument("--action-timeout", type=float, default=30)
    parser.add_argument("--interval", type=float, default=.1)
    parser.add_argument("--no-reconnect", action="store_true")
    args = parser.parse_args()
    provider = "gateway" if args.provider == "fixed" and args.model_url else args.provider
    model = make_model(provider, args.model, args.model_url, args.model_token_env,
                       args.model_timeout, args.cache_age)
    if args.host:
        run(args.host, args.port, log_path=args.log, model=model, focal_px=args.focal_px,
            action_timeout_s=args.action_timeout, reconnect=not args.no_reconnect,
            interval_s=args.interval, samples=args.samples)
    else:
        rows = demo(model, args.focal_px)
        if args.log:
            args.log.parent.mkdir(parents=True, exist_ok=True)
            args.log.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
