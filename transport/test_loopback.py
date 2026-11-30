import unittest

from loopback import RobotEndpoint


class LoopbackTest(unittest.TestCase):
    def test_accept_complete_and_deduplicate(self):
        calls = []
        now = [1000]
        robot = RobotEndpoint(calls.append, lambda: now[0])
        observation = robot.observe()
        request = {"v": 1, "session": observation["session"], "type": "request",
                   "id": "r1", "frame_id": observation["frame_id"],
                   "max_age_ms": 200, "intent": "hold"}
        self.assertEqual([x["status"] for x in robot.handle(request)], ["accepted", "completed"])
        self.assertEqual(robot.handle(request)[-1]["status"], "completed")
        self.assertEqual(calls, ["hold"])
        now[0] = 1201
        request["id"] = "r2"
        self.assertEqual(robot.handle(request)[0]["reason"], "stale_frame")
        self.assertEqual(calls, ["hold"])

    def test_old_session_cannot_execute(self):
        robot = RobotEndpoint(lambda intent: self.fail("executed"), lambda: 1000)
        frame = robot.observe()
        request = {"v": 1, "session": "old", "type": "request", "id": "x",
                   "frame_id": frame["frame_id"], "max_age_ms": 200, "intent": "attack"}
        self.assertEqual(robot.handle(request)[0]["reason"], "wrong_session")

    def test_accept_is_emitted_before_execution_and_new_session_invalidates_frame(self):
        calls = []
        robot = RobotEndpoint(calls.append, lambda: 1000)
        frame = robot.observe()
        request = {"v": 1, "session": frame["session"], "type": "request", "id": "x",
                   "frame_id": frame["frame_id"], "max_age_ms": 200, "intent": "hold"}
        replies = robot.handle_stream(request)
        self.assertEqual(next(replies)["status"], "accepted")
        self.assertEqual(calls, [])
        self.assertEqual(next(replies)["status"], "completed")
        self.assertEqual(calls, ["hold"])
        robot.new_session()
        self.assertEqual(robot.handle(request)[0]["reason"], "wrong_session")


if __name__ == "__main__":
    unittest.main()
