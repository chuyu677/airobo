"""Simulate DeepSeek selecting hold, stand, or wave for a supervised demo.

Run the deterministic demo: python tools/deepseek_demo_decisions.py
Use DeepSeek with synthetic observations:
    python tools/deepseek_demo_decisions.py --live
Set DEEPSEEK_API_KEY in the environment for live mode.
"""
import argparse
import json
import math
import os
import ssl
import sys
import time
from dataclasses import asdict, dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ACTIONS = frozenset({"hold", "stand", "wave"})
ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
TIMEOUT_S = 8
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


def deepseek_decision(observation, api_key, max_age_s=5):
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
        try:
            response = urlopen(request, timeout=min(TIMEOUT_S, remaining))
        except URLError as exc:
            if isinstance(exc.reason, ssl.SSLEOFError):
                if attempt == 0:
                    continue
                raise exc.reason from exc
            raise
        with response:
            result = json.load(response)
        break
    choice = result["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("Incomplete model response")
    return choice["message"]["content"]


def decide(observation, model, max_age_s, clock=time.monotonic):
    def fresh():
        return 0 <= clock() - observation.captured_s <= max_age_s

    if not fresh():
        return "hold", "stale_observation"
    allowed = observation.allowed_actions()
    if allowed == {"hold"}:
        return "hold", "local_gate"
    try:
        proposed = parse_action(model(observation))
    except HTTPError as exc:
        return "hold", f"http_{exc.code}"
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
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
    parser.add_argument("--max-age", type=float, default=5)
    args = parser.parse_args()
    if not math.isfinite(args.max_age) or args.max_age <= 0:
        parser.error("--max-age must be positive and finite")
    key = os.environ.get("DEEPSEEK_API_KEY")
    if args.live and not key:
        parser.error("--live requires DEEPSEEK_API_KEY")
    model = (lambda observation: deepseek_decision(observation, key, args.max_age)) if args.live else fixture_model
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
        action, reason = decide(observation, model, args.max_age)
        matched = action == expected
        print(json.dumps({
            "mode": "live_model_simulated_executor" if args.live else "fixture",
            "posture": posture, "greeted": greeted, "space_clear": space_clear,
            "expected": expected, "simulated_action": action, "reason": reason,
            "match": matched, "elapsed_ms": round((time.monotonic() - start) * 1000, 1),
        }))
        passed = passed and matched
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
