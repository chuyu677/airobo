"""Offline unit tests for Qwen3-VL-Flash and GPT-6 Astra decision adapters."""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.model_gpt6_astra import GPT6AstraDecisionModel
from agent.model_qwen import AsyncDecisionCache, QwenVLDecisionModel

SAMPLE_SUMMARY = {
    "session": "demo",
    "frame_id": 4,
    "self_state": "ready",
    "boundary": "unknown",
    "target_visible": True,
    "target_offset_px": 5.0,
    "target_distance_m": 0.20,
    "target_yaw_deg": 1.0,
    "pending_action": None,
}


class TestModelAdapters(unittest.TestCase):
    def test_qwen_chat_completions_multimodal_payload_and_parse(self) -> None:
        captured = {}

        def fake_post(url, headers, payload, timeout_s):
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = payload
            return {"choices": [{"message": {"content": '{"intent": "attack"}'}}]}

        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-qwen-key"}):
            model = QwenVLDecisionModel(frame_provider=lambda: b"\xff\xd8\xff\xd9", http_post=fake_post)
            intent = model(SAMPLE_SUMMARY)

        self.assertEqual(intent, "attack")
        self.assertTrue(captured["url"].endswith("/chat/completions"))
        self.assertEqual(captured["payload"]["model"], "qwen3-vl-flash")
        self.assertEqual(len(captured["payload"]["messages"][1]["content"]), 2)
        self.assertEqual(captured["payload"]["messages"][1]["content"][1]["type"], "image_url")

    def test_gpt6_astra_responses_api_payload_and_parse(self) -> None:
        captured = {}

        def fake_post(url, headers, payload, timeout_s):
            captured["url"] = url
            captured["payload"] = payload
            return {"output_text": '{"intent": "approach"}'}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-openai-key"}):
            model = GPT6AstraDecisionModel(frame_provider=lambda: b"\xff\xd8\xff\xd9", http_post=fake_post)
            intent = model(SAMPLE_SUMMARY)

        self.assertEqual(intent, "approach")
        self.assertTrue(captured["url"].endswith("/responses"))
        self.assertEqual(captured["payload"]["model"], "gpt-6-astra")
        user_content = captured["payload"]["input"][0]["content"]
        self.assertEqual(user_content[0]["type"], "input_text")
        self.assertEqual(user_content[1]["type"], "input_image")

    def test_competition_rule_intents_retreat_and_opening_rush(self) -> None:
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-qwen-key", "OPENAI_API_KEY": "test-openai-key"}):
            qwen = QwenVLDecisionModel(
                http_post=lambda *_args: {"choices": [{"message": {"content": '{"intent": "retreat"}'}}]}
            )
            gpt = GPT6AstraDecisionModel(
                http_post=lambda *_args: {"output_text": '{"intent": "opening_rush"}'}
            )
            self.assertEqual(qwen(SAMPLE_SUMMARY), "retreat")
            self.assertEqual(gpt(SAMPLE_SUMMARY), "opening_rush")

    def test_rejects_unregistered_intent(self) -> None:
        def fake_post(url, headers, payload, timeout_s):
            return {"output_text": '{"intent": "backflip"}'}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-openai-key"}):
            model = GPT6AstraDecisionModel(http_post=fake_post)
            with self.assertRaises(ValueError):
                model(SAMPLE_SUMMARY)

    def test_missing_api_key_raises(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            qwen = QwenVLDecisionModel()
            gpt = GPT6AstraDecisionModel()
            with self.assertRaises(ValueError):
                qwen(SAMPLE_SUMMARY)
            with self.assertRaises(ValueError):
                gpt(SAMPLE_SUMMARY)

    def test_async_cache_stays_under_100ms_budget(self) -> None:
        def slow_model(_summary):
            time.sleep(0.15)
            return "turn_left"

        cached = AsyncDecisionCache(slow_model, min_interval_s=0.05)
        t0 = time.perf_counter()
        first = cached(SAMPLE_SUMMARY)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(first, "hold")
        self.assertLess(elapsed_ms, 50.0)

        time.sleep(0.22)
        second = cached(SAMPLE_SUMMARY)
        self.assertEqual(second, "turn_left")
        self.assertIsNone(cached.diagnostics["last_error"])


if __name__ == "__main__":
    unittest.main()
