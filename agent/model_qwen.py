"""Qwen3-VL-Flash decision model adapter compatible with PR #1's DecisionAdapter contract.

Implements `model(summary) -> intent` (matching `agent/decision.py` & `agent/model_contract.py`)
using Alibaba DashScope's OpenAI-compatible Chat Completions API (pure Python stdlib).

Hardened against P1-P3 edge cases:
  - Defaults `allowed_intents` to PR #1's exact 6-intent allowlist (`BASE_INTENTS`), with
    opt-in `EXTENDED_INTENTS` (`opening_rush`, `retreat`) kept strictly in sync with prompt.
  - Bounded HTTP response read (`MAX_HTTP_BYTES = 65536`) + strict `allow_nan=False` JSON.
  - Frame freshness check on multimodal `frame_provider` (drops stale camera frames).
  - `AsyncDecisionCache` invalidates across session changes, stale wall-clock age, unsafe
    target/boundary/readiness transitions, and one-shot action intents (`attack`, etc.).

Environment variables (no secrets hardcoded):
  - DASHSCOPE_API_KEY (or VLM_API_KEY)
  - QWEN_BASE_URL     (default: https://dashscope.aliyuncs.com/compatible-mode/v1)
  - QWEN_MODEL        (default: qwen3-vl-flash)
"""

from __future__ import annotations

import copy
import base64
import json
import math
import os
import threading
import time
from typing import Any, Callable
from urllib.request import Request, urlopen

BASE_INTENTS = frozenset({"hold", "search", "turn_left", "turn_right", "approach", "attack"})
EXTENDED_INTENTS = BASE_INTENTS | frozenset({"opening_rush", "retreat"})
ONE_SHOT_INTENTS = frozenset({"attack", "opening_rush", "retreat"})
TARGET_REQUIRED_INTENTS = frozenset({"turn_left", "turn_right", "approach", "attack"})

MAX_HTTP_BYTES = 65536


def build_system_prompt(allowed_intents: frozenset[str] = BASE_INTENTS) -> str:
    ordered = ", ".join(sorted(allowed_intents))
    extra_rules = []
    if "opening_rush" in allowed_intents:
        extra_rules.append(
            "Rule 4.2 (#1): Use opening_rush only at match start inside the 300mm start zone (<5s exit). "
        )
    if "retreat" in allowed_intents:
        extra_rules.append(
            "Rule 4.3.3: Use retreat immediately if the opponent is fallen on the mat (mandatory step-back). "
        )
    return (
        "You select one high-level TonyPi combat intent for one observation. "
        "Return ONLY a JSON object with one key, \"intent\". "
        f"Allowed values: {ordered}. "
        + "".join(extra_rules)
        + "Use hold when self_state is not ready, boundary is visible, or another action is pending. "
        "Use search when target_visible is false. "
        "Use attack ONLY when target_visible is true and 0 < target_distance_m <= 0.25. "
        "Never invent target distance or opponent orientation."
    )


def _reject_nonfinite(constant: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {constant}")


def read_bounded_json(resp: Any, max_bytes: int = MAX_HTTP_BYTES) -> dict[str, Any]:
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"Model HTTP response exceeded {max_bytes} bytes")
    parsed = json.loads(raw.decode("utf-8"), parse_constant=_reject_nonfinite)
    if not isinstance(parsed, dict):
        raise ValueError("Model HTTP response must be a JSON object")
    return parsed


def parse_intent_json(text: str, allowed_intents: frozenset[str] = BASE_INTENTS) -> str:
    """Extract and validate one registered intent string from raw model text."""
    if not isinstance(text, str):
        raise ValueError("Model content must be a string")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    parsed = json.loads(cleaned, parse_constant=_reject_nonfinite)
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"intent"} or type(parsed.get("intent")) is not str:
        raise ValueError("Model response must be a JSON object with single string key 'intent'")
    intent = parsed["intent"].strip()
    if intent not in allowed_intents:
        raise ValueError(f"Unregistered intent returned by model: {intent!r}")
    return intent


def resolve_fresh_frame(
    frame_provider: Callable[[], bytes | tuple[bytes, float] | None] | None,
    max_frame_age_s: float = 0.5,
) -> bytes | None:
    """Unpack optional `(jpeg_bytes, capture_monotonic_s)` and drop stale frames."""
    if frame_provider is None:
        return None
    item = frame_provider()
    if item is None:
        return None
    if isinstance(item, tuple):
        if len(item) != 2:
            raise ValueError("frame_provider tuple must be (jpeg_bytes, capture_monotonic_s)")
        jpeg_bytes, captured_at = item
        if type(captured_at) not in (int, float) or not math.isfinite(captured_at):
            return None
        age = time.monotonic() - float(captured_at)
        if age < 0.0 or age > max_frame_age_s:
            return None
    else:
        jpeg_bytes = item
    if not isinstance(jpeg_bytes, (bytes, bytearray)) or len(jpeg_bytes) == 0:
        return None
    return bytes(jpeg_bytes)


def is_intent_safe_for_summary(intent: str, summary: dict[str, Any]) -> bool:
    """Re-validate an intent against the CURRENT observation summary before returning."""
    if summary.get("pending_action") is not None:
        return intent == "hold"
    if summary.get("self_state") != "ready" or summary.get("boundary") == "visible":
        return intent == "hold"
    target_visible = summary.get("target_visible") is True
    if not target_visible and intent in TARGET_REQUIRED_INTENTS:
        return False
    if intent == "attack":
        dist = summary.get("target_distance_m")
        if type(dist) not in (int, float) or not math.isfinite(dist) or dist <= 0.0 or dist > 0.25:
            return False
    return True


class QwenVLDecisionModel:
    """Synchronous callable `model(summary) -> intent` backed by DashScope Qwen-VL."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        token_env: str = "DASHSCOPE_API_KEY",
        timeout_s: float = 3.0,
        allowed_intents: frozenset[str] = BASE_INTENTS,
        max_frame_age_s: float = 0.5,
        frame_provider: Callable[[], bytes | tuple[bytes, float] | None] | None = None,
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
        self.allowed_intents = frozenset(allowed_intents)
        self.max_frame_age_s = max_frame_age_s
        self.frame_provider = frame_provider
        self._http_post = http_post or self._default_post

    @staticmethod
    def _default_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        req = Request(url, data=data, headers=headers, method="POST")
        with urlopen(req, timeout=timeout_s) as resp:
            return read_bounded_json(resp, max_bytes=MAX_HTTP_BYTES)

    def build_payload(self, summary: dict[str, Any], jpeg_bytes: bytes | None = None) -> dict[str, Any]:
        state_json = json.dumps({"state": summary}, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        user_content: list[dict[str, Any]] = [{"type": "text", "text": state_json}]
        if jpeg_bytes:
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            user_content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        return {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 64,
            "messages": [
                {"role": "system", "content": build_system_prompt(self.allowed_intents)},
                {"role": "user", "content": user_content},
            ],
        }

    def __call__(self, summary: dict[str, Any]) -> str:
        token = os.environ.get(self.token_env) or os.environ.get("VLM_API_KEY")
        if not token:
            raise ValueError(f"Missing API key in environment variable {self.token_env}")
        jpeg_bytes = resolve_fresh_frame(self.frame_provider, max_frame_age_s=self.max_frame_age_s)
        payload = self.build_payload(summary, jpeg_bytes=jpeg_bytes)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        body = self._http_post(f"{self.base_url}/chat/completions", headers, payload, self.timeout_s)
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("Malformed Chat Completions payload: missing choices[0]")
        msg = choices[0].get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), str):
            raise ValueError("Malformed Chat Completions payload: missing message.content")
        intent = parse_intent_json(msg["content"], allowed_intents=self.allowed_intents)
        return intent if is_intent_safe_for_summary(intent, summary) else "hold"


class AsyncDecisionCache:
    """Non-blocking wrapper keeping cloud VLMs under DecisionAdapter's 100ms timeout safely."""

    def __init__(
        self,
        inner_model: Callable[[dict[str, Any]], str],
        min_interval_s: float = 0.8,
        max_cache_age_s: float = 1.5,
        allowed_intents: frozenset[str] = BASE_INTENTS,
    ) -> None:
        self.inner_model = inner_model
        self.min_interval_s = min_interval_s
        self.max_cache_age_s = max_cache_age_s
        self.allowed_intents = frozenset(allowed_intents)
        self._lock = threading.Lock()
        self._cached_intent: str | None = None
        self._cached_session: str | None = None
        self._cached_at: float = 0.0
        self._last_error: str | None = None
        self._last_latency_ms: float = 0.0
        self._last_started: float = 0.0
        self._in_flight: bool = False
        self._generation = 0
        self._context = None
        self._frame_id = -1
        self._cached_frame = None

    def _run_background(self, summary: dict[str, Any], req_session: str | None, generation: int, started: float) -> None:
        t0 = time.perf_counter()
        try:
            intent = self.inner_model(summary)
            if type(intent) is not str or intent not in self.allowed_intents:
                raise ValueError("invalid intent")
            err = None
        except Exception as exc:
            intent = None
            err = f"{type(exc).__name__}: {exc}"
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        now = time.monotonic()
        with self._lock:
            if (err is None and generation == self._generation
                    and 0 <= now - started <= self.max_cache_age_s):
                self._cached_intent = intent
                self._cached_session = req_session
                self._cached_at = started
                self._cached_frame = summary.get("frame_id")
            else:
                self._cached_intent = None
            self._last_error = err
            self._last_latency_ms = latency_ms
            self._in_flight = False

    def __call__(self, summary: dict[str, Any]) -> str:
        now = time.monotonic()
        cur_session = summary.get("session") if isinstance(summary.get("session"), str) else None
        context = tuple(summary.get(k) for k in ("session", "self_state", "boundary",
                        "target_visible", "target_offset_px", "target_distance_m",
                        "target_yaw_deg", "pending_action"))
        frame = summary.get("frame_id")
        with self._lock:
            if context != self._context or type(frame) is not int or frame < self._frame_id:
                self._generation += 1
                self._cached_intent = None
                self._context = context
            self._frame_id = frame if type(frame) is int else -1
            if type(frame) is not int or not cur_session:
                return "hold"
            if self._cached_session != cur_session:
                self._cached_intent = None
            if not self._in_flight and (now - self._last_started) >= self.min_interval_s:
                self._in_flight = True
                self._last_started = now
                threading.Thread(
                    target=self._run_background,
                    args=(copy.deepcopy(summary), cur_session, self._generation, now),
                    daemon=True,
                ).start()

            intent = self._cached_intent
            if intent is None or (now - self._cached_at) > self.max_cache_age_s:
                self._cached_intent = None
                return "hold"
            if not is_intent_safe_for_summary(intent, summary):
                self._cached_intent = None
                return "hold"
            if intent in ONE_SHOT_INTENTS:
                # Consume one-shot strikes/retreats so one VLM reply never fires twice
                self._cached_intent = None
            return intent

    def invalidate(self):
        """Discard cached and in-flight decisions on disconnect or action submission."""
        with self._lock:
            self._generation += 1
            self._cached_intent = None
            self._context = None
            self._frame_id = -1

    @property
    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cached_intent": self._cached_intent,
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
                "in_flight": self._in_flight,
            }
