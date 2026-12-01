"""Offline regression tests for Qwen3-VL-Flash and GPT-6 Astra decision adapters."""

from __future__ import annotations

import io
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
from agent.model_qwen import (
    AsyncDecisionCache,
    BASE_INTENTS,
    EXTENDED_INTENTS,
    QwenVLDecisionModel,
    read_bounded_json,
)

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
    def test_default_allowlist_matches_pr1_base_intents(self) -> None:
        qwen = QwenVLDecisionModel()
        gpt = GPT6AstraDecisionModel()
        self.assertEqual(qwen.allowed_intents, BASE_INTENTS)
        self.assertEqual(gpt.allowed_intents, BASE_INTENTS)
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "k"}):
            qwen_strict = QwenVLDecisionModel(
                http_post=lambda *_a: {"choices": [{"message": {"content": '{"intent":"retreat"}'}}]}
            )
            with self.assertRaises(ValueError):
                qwen_strict(SAMPLE_SUMMARY)

    def test_opt_in_extended_competition_intents(self) -> None:
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "k", "OPENAI_API_KEY": "k"}):
            qwen = QwenVLDecisionModel(
                allowed_intents=EXTENDED_INTENTS,
                http_post=lambda *_a: {"choices": [{"message": {"content": '{"intent": "retreat"}'}}]},
            )
            gpt = GPT6AstraDecisionModel(
                allowed_intents=EXTENDED_INTENTS,
                http_post=lambda *_a: {"output_text": '{"intent": "opening_rush"}'},
            )
            self.assertEqual(qwen(SAMPLE_SUMMARY), "retreat")
            self.assertEqual(gpt(SAMPLE_SUMMARY), "opening_rush")

    def test_qwen_chat_completions_multimodal_and_stale_frame_drop(self) -> None:
        captured = {}

        def fake_post(url, headers, payload, timeout_s):
            captured["payload"] = payload
            return {"choices": [{"message": {"content": '{"intent": "attack"}'}}]}

        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-qwen-key"}):
            fresh = QwenVLDecisionModel(
                frame_provider=lambda: (b"\xff\xd8\xff\xd9", time.monotonic()),
                http_post=fake_post,
            )
            self.assertEqual(fresh(SAMPLE_SUMMARY), "attack")
            self.assertEqual(len(captured["payload"]["messages"][1]["content"]), 2)

            stale = QwenVLDecisionModel(
                frame_provider=lambda: (b"\xff\xd8\xff\xd9", time.monotonic() - 2.0),
                http_post=fake_post,
            )
            self.assertEqual(stale(SAMPLE_SUMMARY), "attack")
            # Stale camera image must be dropped rather than sent to VLM
            self.assertEqual(len(captured["payload"]["messages"][1]["content"]), 1)

    def test_gpt6_astra_responses_api_and_unsafe_attack_downgraded(self) -> None:
        def fake_post(url, headers, payload, timeout_s):
            return {"output": [{"content": [{"text": '{"intent": "attack"}'}]}]}

        far_summary = dict(SAMPLE_SUMMARY, target_distance_m=0.60)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-openai-key"}):
            model = GPT6AstraDecisionModel(http_post=fake_post)
            self.assertEqual(model(SAMPLE_SUMMARY), "attack")
            self.assertEqual(model(far_summary), "hold")

    def test_bounded_json_rejects_oversized_and_nan(self) -> None:
        big = io.BytesIO(b"{" + b" " * 200 + b"}")
        with self.assertRaises(ValueError):
            read_bounded_json(big, max_bytes=64)
        nan_stream = io.BytesIO(b'{"intent": NaN}')
        with self.assertRaises(ValueError):
            read_bounded_json(nan_stream, max_bytes=64)

    def test_async_cache_invalidates_on_session_state_and_one_shot(self) -> None:
        def slow_attack(_summary):
            time.sleep(0.06)
            return "attack"

        cached = AsyncDecisionCache(slow_attack, min_interval_s=0.5, max_cache_age_s=1.0)
        self.assertEqual(cached(SAMPLE_SUMMARY), "hold")
        time.sleep(0.10)
        # First read consumes one-shot 'attack'
        self.assertEqual(cached(SAMPLE_SUMMARY), "attack")
        # Immediate second read must NOT re-fire stale one-shot 'attack'
        self.assertEqual(cached(SAMPLE_SUMMARY), "hold")

        # Continuous intent ('turn_left') must invalidate if session changes or target disappears
        cached_turn = AsyncDecisionCache(lambda _s: "turn_left", min_interval_s=0.5, max_cache_age_s=1.0)
        cached_turn(SAMPLE_SUMMARY)
        time.sleep(0.03)
        self.assertEqual(cached_turn(SAMPLE_SUMMARY), "turn_left")
        lost_target = dict(SAMPLE_SUMMARY, target_visible=False)
        self.assertEqual(cached_turn(lost_target), "hold")
        new_session = dict(SAMPLE_SUMMARY, session="demo_new")
        self.assertEqual(cached_turn(new_session), "hold")


if __name__ == "__main__":
    unittest.main()
