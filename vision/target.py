"""Configurable colour-target acquisition for offline frames or robot camera images.

This is a baseline detector, not a claim that the opponent has a known colour.
"""

from PIL import Image


def observe_target(image, *, rgb_min, rgb_max, min_pixels=30,
                   focal_px=None, target_width_m=None, color_order="RGB"):
    """Return target offset and optional pinhole range from a selected colour.

    Calibration is required for range. Camera frame is assumed to be unrotated.
    """
    if len(rgb_min) != 3 or len(rgb_max) != 3:
        raise ValueError("RGB bounds need three channels")
    if (focal_px is None) != (target_width_m is None):
        raise ValueError("focal length and target width must be supplied together")
    if focal_px is not None and (focal_px <= 0 or target_width_m <= 0):
        raise ValueError("calibration values must be positive")
    if color_order not in {"RGB", "BGR"}:
        raise ValueError("color_order must be RGB or BGR")
    rgb = image.convert("RGB") if isinstance(image, Image.Image) else Image.fromarray(image).convert("RGB")
    width, height = rgb.size
    matches = []
    for y in range(height):
        for x in range(width):
            px = rgb.getpixel((x, y))
            if color_order == "BGR":
                px = px[::-1]
            if all(rgb_min[i] <= px[i] <= rgb_max[i] for i in range(3)):
                matches.append((x, y))
    if len(matches) < min_pixels:
        return {"visible": False, "offset_px": None, "distance_m": None,
                "yaw_deg": None, "bbox_px": None}
    left = min(p[0] for p in matches)
    right = max(p[0] for p in matches)
    top = min(p[1] for p in matches)
    bottom = max(p[1] for p in matches)
    bbox_width = right - left + 1
    return {"visible": True, "offset_px": (left + right) / 2 - (width - 1) / 2,
            "distance_m": (focal_px * target_width_m / bbox_width
                           if focal_px is not None else None),
            "yaw_deg": None, "bbox_px": [left, top, right, bottom]}
