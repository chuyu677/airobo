"""复制并改名。输入一张图片，指出竖直蓝色色带中心的横坐标。"""

import argparse
from pathlib import Path

from PIL import Image


def observe(image: Image.Image) -> dict:
    rgb = image.convert("RGB")
    width, height = rgb.size
    pixels = rgb.load()
    columns = []
    for x in range(width):
        blue_count = 0
        for y in range(height):
            red, green, blue = pixels[x, y]
            if blue >= 140 and blue - red > 50 and blue - green > 40:
                blue_count += 1
        if blue_count * 2 >= height:
            columns.append(x)
    # 本示例面向一条连续竖带。多段候选时保留未知，便于后续改进。
    if columns and columns[-1] - columns[0] + 1 == len(columns):
        return {"boundary": "visible", "center_x_px": (columns[0] + columns[-1]) / 2}
    return {"boundary": "unknown", "center_x_px": None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    with Image.open(parser.parse_args().image) as frame:
        print(observe(frame))
