"""Convert an image sequence into observation JSONL for offline harness input.

Example: python vision/acquire.py fixtures/vision --rgb-min 0,0,150 --rgb-max 80,80,255
"""

import argparse
import json
from pathlib import Path
from PIL import Image
from target import observe_target


def rgb(text):
    values = tuple(int(value) for value in text.split(","))
    if len(values) != 3 or any(not 0 <= value <= 255 for value in values):
        raise argparse.ArgumentTypeError("expected R,G,B bytes")
    return values


def acquire(directory, rgb_min, rgb_max, *, focal_px=None, target_width_m=None,
            frame_interval_ms=100):
    files = sorted(p for p in Path(directory).iterdir()
                   if p.suffix.lower() in {".png", ".jpg", ".jpeg"})
    if not files:
        raise ValueError("no images")
    for number, path in enumerate(files, 1):
        with Image.open(path) as image:
            target = observe_target(image, rgb_min=rgb_min, rgb_max=rgb_max,
                                    focal_px=focal_px, target_width_m=target_width_m)
        yield {"v": 1, "session": "offline-images", "type": "observation",
               "frame_id": number, "capture_ms": (number - 1) * frame_interval_ms,
               "state": "unknown", "boundary": "unknown", "target": target,
               "source": path.name}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rgb-min", type=rgb, required=True)
    parser.add_argument("--rgb-max", type=rgb, required=True)
    parser.add_argument("--focal-px", type=float)
    parser.add_argument("--target-width-m", type=float)
    parser.add_argument("--frame-interval-ms", type=int, default=100)
    args = parser.parse_args()
    for observation in acquire(args.directory, args.rgb_min, args.rgb_max,
                               focal_px=args.focal_px, target_width_m=args.target_width_m,
                               frame_interval_ms=args.frame_interval_ms):
        print(json.dumps(observation, ensure_ascii=False, sort_keys=True))
