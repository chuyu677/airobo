import unittest

from PIL import Image
from target import observe_target


class TargetTest(unittest.TestCase):
    def test_bbox_offset_and_optional_range(self):
        image = Image.new("RGB", (100, 50), "black")
        for y in range(10, 20):
            for x in range(60, 80):
                image.putpixel((x, y), (230, 20, 10))
        args = {"rgb_min": (200, 0, 0), "rgb_max": (255, 50, 50)}
        found = observe_target(image, **args)
        self.assertTrue(found["visible"])
        self.assertEqual(found["bbox_px"], [60, 10, 79, 19])
        self.assertEqual(found["offset_px"], 20)
        self.assertIsNone(found["distance_m"])
        self.assertEqual(observe_target(image, focal_px=200, target_width_m=.1,
                                        **args)["distance_m"], 1)

    def test_missing_target(self):
        image = Image.new("RGB", (20, 20), "black")
        target = observe_target(image, rgb_min=(200, 0, 0), rgb_max=(255, 50, 50))
        self.assertFalse(target["visible"])


if __name__ == "__main__":
    unittest.main()
