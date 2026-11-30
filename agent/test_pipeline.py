import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
from target import observe_target
from decision import DecisionAdapter, MatchState


def image_with_target(left, width):
    image = Image.new("RGB", (100, 60), "black")
    for y in range(15, 45):
        for x in range(left, left + width):
            image.putpixel((x, y), (240, 10, 10))
    return image


class PipelineTest(unittest.TestCase):
    def test_pixels_to_position_to_action(self):
        state = MatchState(focal_px=100)
        policy = DecisionAdapter()
        for frame, left, width, expected in [(1, 40, 20, "approach"),
                                             (2, 25, 50, "attack")]:
            target = observe_target(image_with_target(left, width),
                                    rgb_min=(200, 0, 0), rgb_max=(255, 30, 30),
                                    focal_px=100, target_width_m=.1)
            state.update({"v": 1, "type": "observation", "session": "s",
                          "frame_id": frame, "capture_ms": frame * 100,
                          "state": "ready", "boundary": "unknown", "target": target})
            self.assertEqual(policy.decide(state), expected)
        self.assertAlmostEqual(state.summary()["relative_state"]["target_z_m"], .2)


if __name__ == "__main__":
    unittest.main()
