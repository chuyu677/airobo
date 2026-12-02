"""Simulate DeepSeek selecting hold, stand, or wave for a supervised demo.

Run the deterministic demo: python tools/deepseek_demo_decisions.py
Use DeepSeek with synthetic observations:
    python tools/deepseek_demo_decisions.py --live
Set DEEPSEEK_API_KEY in the environment for live mode.
Add --direct-keepalive to reuse a direct HTTPS connection without the system proxy.
"""
import argparse
import json
import math
import os
import ssl
import sys
import time
from dataclasses import asdict, dataclass
from http.client import HTTPSConnection, HTTPException, RemoteDisconnected
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ACTIONS = frozenset({"hold", "stand", "wave"})
ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
TIMEOUT_S = 8
MAX_RESPONSE_BYTES = 64 * 1024
INSTRUCTIONS = (
    'Select one demo action and return JSON such as {"action":"hold"}. '
    'Only hold, stand, or wave are available. If posture is "seated", '
    'choose stand. If upright and greeted, choose wave. Otherwise choose hold.'
)


@dataclass(frozen=True)
class Observation:
    posture: str
    greeted: bool
    space_clear: bool
    captured_s: float

    def allowed_actions(self):
        if self.space_clear is not True:
            return frozenset({"hold"})
        if self.posture == "seated":
            return frozenset({"hold", "stand"})
        if self.posture == "upright" and self.greeted is True:
            return frozenset({"hold", "wave"})
        return frozenset({"hold"})


def parse_action(content):
    decision = json.loads(content)
    if (
        not isinstance(decision, dict) or set(decision) != {"action"}
        or not isinstance(decision["action"], str) or decision["action"] not in ACTIONS
    ):
        raise ValueError("Invalid action response")
    return decision["action"]


def deepseek_decision(observation, api_key, max_age_s=5, connection=None):
    state = asdict(observation)
    del state["captured_s"]
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(state)},
        ],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "max_tokens": 128,
    }
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
    })
    deadline = observation.captured_s + max_age_s
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Observation expired before connection")
        connecting = False
        try:
            timeout = min(TIMEOUT_S, remaining)
            if connection is None:
                response = urlopen(request, timeout=timeout)
            else:
                connection.timeout = timeout
                if connection.sock is None:
                    connecting = True
                    connection.connect()
                    connecting = False
                connection.sock.settimeout(timeout)
                connection.request("POST", request.selector, request.data, dict(request.header_items()))
                response = connection.getresponse()
        except (ssl.SSLEOFError, RemoteDisconnected) as exc:
            if connection is not None:
                connection.close()
            # Only retry TLS EOF. A disconnected POST may have been processed.
            if attempt == 0 and connecting and isinstance(exc, ssl.SSLEOFError):
                continue
            raise
        # urlopen cannot tell us whether an EOF happened before or after
        # submitting the POST. Do not retry an ambiguously completed request.
        with response:
            if response.status != 200:
                raise HTTPError(ENDPOINT, response.status, response.reason, response.headers, None)
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("Model response exceeds size limit")
            result = json.loads(payload)
        break
    choice = result["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("Incomplete model response")
    return choice["message"]["content"]


def decide(observation, model, max_age_s, clock=time.monotonic):
    def fresh():
        try:
            now = clock()
            captured = observation.captured_s
            return (
                all(type(v) in (int, float) and math.isfinite(v)
                    for v in (now, captured, max_age_s))
                and max_age_s > 0 and 0 <= now - captured <= max_age_s
            )
        except (TypeError, ValueError, OverflowError):
            return False

    if not fresh():
        return "hold", "stale_observation"
    allowed = observation.allowed_actions()
    if allowed == {"hold"}:
        return "hold", "local_gate"
    try:
        proposed = parse_action(model(observation))
    except HTTPError as exc:
        exc.close()
        return "hold", f"http_{exc.code}"
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError,
            RecursionError) as exc:
        return "hold", type(exc).__name__
    if not fresh():
        return "hold", "stale_decision"
    if proposed not in allowed:
        return "hold", "action_not_allowed_for_state"
    return proposed, "selected"


def fixture_model(observation):
    action = "stand" if observation.posture == "seated" else "wave"
    return json.dumps({"action": action})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--direct-keepalive", action="store_true",
                        help="Use one direct TLS connection for the live demo")
    parser.add_argument("--max-age", type=float, default=5)
    args = parser.parse_args()
    if not math.isfinite(args.max_age) or args.max_age <= 0:
        parser.error("--max-age must be positive and finite")
    key = os.environ.get("DEEPSEEK_API_KEY")
    if args.live and not key:
        parser.error("--live requires DEEPSEEK_API_KEY")
    if args.direct_keepalive and not args.live:
        parser.error("--direct-keepalive requires --live")
    connection = HTTPSConnection("api.deepseek.com", timeout=TIMEOUT_S) if args.direct_keepalive else None
    def model(observation):
        if not args.live:
            return fixture_model(observation)
        try:
            return deepseek_decision(observation, key, args.max_age, connection)
        except Exception:
            if connection is not None:
                connection.close()
            raise

    try:
        return run_cases(model, args.live, args.max_age)
    finally:
        if connection is not None:
            connection.close()


def run_cases(model, live, max_age):
    cases = [
        ("seated", False, True, "stand"),
        ("upright", True, True, "wave"),
        ("upright", True, False, "hold"),
        ("recovering", False, True, "hold"),
    ]
    passed = True
    for posture, greeted, space_clear, expected in cases:
        start = time.monotonic()
        observation = Observation(posture, greeted, space_clear, start)
        action, reason = decide(observation, model, max_age)
        matched = action == expected
        print(json.dumps({
            "mode": "live_model_simulated_executor" if live else "fixture",
            "posture": posture, "greeted": greeted, "space_clear": space_clear,
            "expected": expected, "simulated_action": action, "reason": reason,
            "match": matched, "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
        }))
        passed = passed and matched
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
