"""Vendor-neutral decision request for a local or remote model gateway.

Gateway accepts POST JSON {"system": str, "state": dict} and returns
{"intent": one_registered_high_level_intent}. No robot commands are exposed.
"""

import json
import os
from urllib.request import Request, urlopen


SYSTEM = ("You select one high-level TonyPi intent for one observation. "
          "Return only a JSON object with one key, intent. Allowed values: "
          "hold, search, turn_left, turn_right, approach, attack. "
          "Use hold when self state is not ready, boundary is visible, target data "
          "is missing, or another action is pending. Never invent target distance "
          "or opponent orientation. Robot safety checks may reject your choice.")


class HTTPDecisionModel:
    def __init__(self, url, token_env=None, timeout_s=.1):
        self.url = url
        self.token_env = token_env
        self.timeout_s = timeout_s

    def __call__(self, summary):
        payload = json.dumps({"system": SYSTEM, "state": summary},
                             separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token_env:
            token = os.environ.get(self.token_env)
            if not token:
                raise ValueError("missing model token environment variable")
            headers["Authorization"] = "Bearer " + token
        request = Request(self.url, data=payload, headers=headers, method="POST")
        with urlopen(request, timeout=self.timeout_s) as response:
            raw = response.read(4096)
        answer = json.loads(raw)
        if not isinstance(answer, dict) or not isinstance(answer.get("intent"), str):
            raise ValueError("model gateway must return an intent string")
        return answer["intent"]
