import unittest

from robot_adapter import imu_posture


class SensorsTest(unittest.TestCase):
    def test_imu_posture(self):
        self.assertEqual(imu_posture(None)["state"], "unknown")
        self.assertEqual(imu_posture((0, 0, -1))["state"], "fallen_back")
        self.assertEqual(imu_posture((0, 0, 1))["state"], "fallen_front")


if __name__ == "__main__":
    unittest.main()
