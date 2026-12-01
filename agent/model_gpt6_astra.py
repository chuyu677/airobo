"""GPT-6 Astra decision model adapter compatible with PR #1's DecisionAdapter contract.

Implements `model(summary) -> intent` using OpenAI's Responses API (`POST /v1/responses`,
default model `gpt-6-astra`) in pure Python standard library (zero pip dependencies).

Environment variables (no secrets hardcoded):
  - OPENAI_API_KEY
  - OPENAI_BASE_URL    (default: https://api.openai.com/v1)
  - GPT6_ASTRA_MODEL   (default: gpt-6-astra)
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, Callable
from urllib.request import Request, urlopen

from agent.model_qwen import (
    BASE_INTENTS,
    MAX_HTTP_BYTES,
    build_system_prompt,
    is_intent_safe_for_summary,
    parse_intent_json,
    read_bounded_json,
    resolve_fresh_frame,
)


def extract_responses_text(body: dict[str, Any]) -> str:
    """Extract assistant text from an OpenAI Responses API JSON payload."""
    if isinstance(body.get("output_text"), str) and body["output_text"].strip():
        return body["output_text"]
    output_items = body.get("output")
    if isinstance(output_items, list):
        for item in output_items:
            if not isinstance(item, dict):
                continue
            content_items = item.get("content")
            if not isinstance(content_items, list):
                continue
            for block in content_items:
                if isinstance(block, dict) and isinstance(block.get("text"), str) and block["text"].strip():
                    return block["text"]
    raise ValueError("OpenAI Responses API payload contained no output text")


class GPT6AstraDecisionModel:
    """Synchronous callable `model(summary) -> intent` backed by OpenAI `gpt-6-astra`."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        token_env: str = "OPENAI_API_KEY",
        timeout_s: float = 5.0,
        allowed_intents: frozenset[str] = BASE_INTENTS,
        max_frame_age_s: float = 0.5,
        frame_provider: Callable[[], bytes | tuple[bytes, float] | None] | None = None,
        http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        self.model = model or os.environ.get("GPT6_ASTRA_MODEL") or "gpt-6-astra"
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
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
        content: list[dict[str, Any]] = [{"type": "input_text", "text": state_json}]
        if jpeg_bytes:
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            content.append({"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}"})
        return {
            "model": self.model,
            "instructions": build_system_prompt(self.allowed_intents),
            "max_output_tokens": 64,
            "input": [{"role": "user", "content": content}],
        }

    def __call__(self, summary: dict[str, Any]) -> str:
        token = os.environ.get(self.token_env)
        if not token:
            raise ValueError(f"Missing API key in environment variable {self.token_env}")
        jpeg_bytes = resolve_fresh_frame(self.frame_provider, max_frame_age_s=self.max_frame_age_s)
        payload = self.build_payload(summary, jpeg_bytes=jpeg_bytes)
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        body = self._http_post(f"{self.base_url}/responses", headers, payload, self.timeout_s)
        intent = parse_intent_json(extract_responses_text(body), allowed_intents=self.allowed_intents)
        return intent if is_intent_safe_for_summary(intent, summary) else "hold"
