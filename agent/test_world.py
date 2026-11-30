import unittest

from world import RelativeWorld


class WorldTest(unittest.TestCase):
    def test_relative_estimate(self):
        world = RelativeWorld(focal_px=200)
        first = {"session": "s", "capture_ms": 100, "state": "ready",
                 "target": {"visible": True, "offset_px": 20, "distance_m": 1}}
        self.assertAlmostEqual(world.update(first)["target_x_m"], .1)
        second = {"session": "s", "capture_ms": 200, "state": "ready",
                  "target": {"visible": True, "offset_px": 20, "distance_m": .8}}
        self.assertAlmostEqual(world.update(second)["relative_vz_mps"], -2)
        lost = {"session": "s", "capture_ms": 300, "state": "ready", "target": {"visible": False}}
        self.assertIsNone(world.update(lost)["target_z_m"])
        self.assertIsNone(world.summary()["relative_vz_mps"])


if __name__ == "__main__":
    unittest.main()
