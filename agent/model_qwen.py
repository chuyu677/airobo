"""Qwen3-VL-Flash decision model adapter compatible with PR #1's DecisionAdapter contract.

Implements `model(summary) -> intent` (matching `agent/decision.py` & `agent/model_contract.py`)
using Alibaba DashScope's OpenAI-compatible Chat Completions API (pure Python stdlib).

Environment variables (no secrets hardcoded):
  - DASHSCOPE_API_KEY (or VLM_API_KEY)
  - QWEN_BASE_URL     (default: https://dashscope.aliyuncs.com/compatible-mode/v1)
  - QWEN_MODEL        (default: qwen3-vl-flash)
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from typing import Any, Callable
from urllib.request import Request, urlopen

BASE_INTENTS = frozenset({"hold", "search", "turn_left", "turn_right", "approach", "attack"})
COMPETITION_INTENTS = BASE_INTENTS | frozenset({"opening_rush", "retreat"})
ALLOWED_INTENTS = COMPETITION_INTENTS

SYSTEM_PROMPT = (
    "You select one high-level TonyPi combat intent for one observation. "
    "Return ONLY a JSON object with one key, \"intent\". "
    "Allowed values: hold, search, turn_left, turn_right, approach, attack, opening_rush, retreat. "
    "Rule 4.2 (#1): Use opening_rush at match start when inside the 300mm start zone (<5s exit bonus). "
    "Rule 4.3.3: Use retreat immediately if the opponent is fallen on the mat (mandatory step-back). "
    "Use hold when self_state is not ready, boundary is visible, or another action is pending. "
    "Use search when target_visible is false. "
    "Use attack ONLY when target_visible is true and 0 < target_distance_m <= 0.25. "
    "Never invent target distance or opponent orientation."
)


def parse_intent_json(text: str, allowed_intents: frozenset[str] = ALLOWED_INTENTS) -> str:
    """Extract and validate one registered intent string from raw model text."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("intent"), str):
        raise ValueError("Model response must be a JSON object containing string key 'intent'")
    intent = parsed["intent"].strip()
    if intent not in allowed_intents:
        raise ValueError(f"Unregistered intent returned by model: {intent!r}")
    return intent


class QwenVLDecisionModel:
    """Synchronous callable `model(summary) -> intent` backed by DashScope Qwen-VL."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        token_env: str = "DASHSCOPE_API_KEY",
        timeout_s: float = 3.0,
        frame_provider: Callable[[], bytes | None] | None = None,
        http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        self.model = model or os.environ.get("QWEN_MODEL") or "qwen3-vl-flash"
        self.base_url = (
            base_url
            or os.environ.get("QWEN_BASE_URL")
            or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        self.token_env = token_env
        self.timeout_s = timeout_s
        self.frame_provider = frame_provider
        self._http_post = http_post or self._default_post

    @staticmethod
    def _default_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        req = Request(url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"), headers=headers, method="POST")
        with urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def build_payload(self, summary: dict[str, Any], jpeg_bytes: bytes | None = None) -> dict[str, Any]:
        user_content: list[dict[str, Any]] = [
            {"type": "text", "text": json.dumps({"state": summary}, separators=(",", ":"), ensure_ascii=False)}
        ]
        if jpeg_bytes:
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            user_content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        return {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 64,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        }

    def __call__(self, summary: dict[str, Any]) -> str:
        token = os.environ.get(self.token_env) or os.environ.get("VLM_API_KEY")
        if not token:
            raise ValueError(f"Missing API key in environment variable {self.token_env}")
        jpeg_bytes = self.frame_provider() if self.frame_provider is not None else None
        payload = self.build_payload(summary, jpeg_bytes=jpeg_bytes)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        body = self._http_post(f"{self.base_url}/chat/completions", headers, payload, self.timeout_s)
        content = body["choices"][0]["message"]["content"]
        return parse_intent_json(content)


class AsyncDecisionCache:
    """Non-blocking wrapper so 500-2000ms cloud VLMs satisfy PR #1's 100ms DecisionAdapter timeout."""

    def __init__(self, inner_model: Callable[[dict[str, Any]], str], min_interval_s: float = 0.8) -> None:
        self.inner_model = inner_model
        self.min_interval_s = min_interval_s
        self._lock = threading.Lock()
        self._latest_intent: str = "hold"
        self._last_error: str | None = None
        self._last_latency_ms: float = 0.0
        self._last_started: float = 0.0
        self._in_flight: bool = False

    def _run_background(self, summary: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        try:
            intent = self.inner_model(summary)
            err = None
        except Exception as exc:
            intent = "hold"
            err = f"{type(exc).__name__}: {exc}"
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with self._lock:
            self._latest_intent = intent if intent in ALLOWED_INTENTS else "hold"
            self._last_error = err
            self._last_latency_ms = latency_ms
            self._in_flight = False

    def __call__(self, summary: dict[str, Any]) -> str:
        now = time.monotonic()
        with self._lock:
            if not self._in_flight and (now - self._last_started) >= self.min_interval_s:
                self._in_flight = True
                self._last_started = now
                threading.Thread(target=self._run_background, args=(dict(summary),), daemon=True).start()
            return self._latest_intent

    @property
    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            return {
                "latest_intent": self._latest_intent,
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
                "in_flight": self._in_flight,
            }
