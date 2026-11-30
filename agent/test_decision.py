import unittest
import time

from decision import DecisionAdapter, MatchState


class DecisionTest(unittest.TestCase):
    def test_summary_and_model_guard(self):
        state = MatchState()
        state.update({"v": 1, "type": "observation", "session": "s", "frame_id": 1,
                      "state": "ready", "boundary": "unknown",
                      "target": {"visible": True, "offset_px": 0, "distance_m": .2}})
        self.assertEqual(state.summary()["target_distance_m"], .2)
        self.assertEqual(DecisionAdapter().decide(state), "attack")
        adapter = DecisionAdapter(lambda summary: "arbitrary_servo_command")
        self.assertEqual(adapter.decide(state), "hold")
        self.assertEqual(adapter.metrics[-1]["error"], "invalid_intent")
        state.pending = {"id": "r1", "intent": "attack"}
        self.assertEqual(adapter.decide(state), "hold")
        state.acknowledge({"type": "ack", "session": "s", "id": "r1", "status": "completed"})
        self.assertIsNone(state.pending)
        with self.assertRaises(ValueError):
            state.update({"v": 1, "type": "observation", "session": "s", "frame_id": 1})

    def test_model_timeout_and_unsafe_attack(self):
        state = MatchState()
        state.update({"v": 1, "type": "observation", "session": "s", "frame_id": 1,
                      "state": "ready", "boundary": "unknown",
                      "target": {"visible": False}})
        self.assertEqual(DecisionAdapter(lambda summary: "attack").decide(state), "hold")
        slow = DecisionAdapter(lambda summary: time.sleep(.05), timeout_ms=1)
        self.assertEqual(slow.decide(state), "hold")
        self.assertEqual(slow.metrics[-1]["error"], "timeout")
        self.assertEqual(slow.decide(state), "hold")
        self.assertEqual(slow.metrics[-1]["error"], "previous_call_running")


if __name__ == "__main__":
    unittest.main()
