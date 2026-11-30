import unittest

from harness import Replay, choose_intent


def event(kind, **fields):
    return {"v": 1, "session": "s", "type": kind, **fields}


class HarnessTest(unittest.TestCase):
    def test_policy(self):
        self.assertEqual(choose_intent({"state": "recovering"}), "hold")
        self.assertEqual(choose_intent({"state": "ready", "boundary": "visible", "target": {"visible": True, "offset_px": 0, "distance_m": .1}}), "hold")
        self.assertEqual(choose_intent({"state": "ready", "target": {"visible": True, "offset_px": -50, "distance_m": .5}}), "turn_left")
        self.assertEqual(choose_intent({"state": "ready", "target": {"visible": True, "offset_px": 0, "distance_m": .5}}), "approach")

    def test_success_and_duplicate(self):
        replay = Replay()
        replay.step(event("observation", frame_id=1, capture_ms=0, state="ready"))
        request = event("request", id="r1", frame_id=1, max_age_ms=200, intent="hold")
        replay.step(request)
        replay.step(event("ack", id="r1", robot_ms=20, status="accepted"))
        replay.step(event("ack", id="r1", robot_ms=80, status="completed"))
        replay.step(request)
        self.assertEqual(replay.results[-1]["verdict"], "duplicate")
        self.assertEqual(replay.results[-1]["detail"], "completed")

    def test_stale_and_missing_frame(self):
        replay = Replay()
        replay.step(event("observation", frame_id=1, capture_ms=0, state="ready"))
        replay.step(event("request", id="r1", frame_id=1, max_age_ms=200, intent="hold"))
        with self.assertRaisesRegex(ValueError, "stale"):
            replay.step(event("ack", id="r1", robot_ms=201, status="accepted"))
        replay.step(event("ack", id="r1", robot_ms=201, status="rejected", reason="stale_frame"))
        replay.step(event("request", id="r2", frame_id=2, max_age_ms=200, intent="hold"))
        self.assertEqual(replay.results[-1]["detail"], "unknown_frame")


if __name__ == "__main__":
    unittest.main()
