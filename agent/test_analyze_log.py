import unittest

from analyze_log import summarize


class AnalyzeTest(unittest.TestCase):
    def test_summary(self):
        row = {"status": "completed", "intent": "hold", "accept_latency_ms": 2,
               "total_latency_ms": 5, "robot_observation_age_ms": 4}
        result = summarize([row])
        self.assertEqual(result["rounds"], 1)
        self.assertEqual(result["accept_p95_ms"], 2)
        self.assertEqual(result["statuses"], {"completed": 1})


if __name__ == "__main__":
    unittest.main()
