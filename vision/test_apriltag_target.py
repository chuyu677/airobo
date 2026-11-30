import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from apriltag_target import AprilTagTarget


class FakeDetector:
    def detect(self, gray):
        return [SimpleNamespace(tag_id=7, center=(60, 20), decision_margin=50)]

    def detection_pose(self, detection, intrinsics, tag_size):
        pose = np.eye(4)
        pose[0, 3] = .1
        pose[2, 3] = .8
        return pose, 0, .01


class TagTest(unittest.TestCase):
    def test_pose_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calibration.npz"
            np.savez(path, mtx_array=np.array([[200, 0, 50], [0, 200, 25], [0, 0, 1]]))
            detector = AprilTagTarget(path, .1, tag_id=7, detector=FakeDetector())
            result = detector(np.zeros((50, 100, 3), dtype=np.uint8))
            self.assertEqual(result["distance_m"], .8)
            self.assertEqual(result["x_m"], .1)


if __name__ == "__main__":
    unittest.main()
