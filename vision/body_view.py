"""Estimate optical roll from near-horizontal scene edges. No object detector."""
import math

import numpy as np


def edge_roll(gray):
    """Return apparent image-line angle in degrees, or None for a weak view."""
    a = np.asarray(gray, dtype=np.float32)
    if a.ndim != 2 or min(a.shape) < 20:
        return None
    gy, gx = np.gradient(a)
    strength = np.hypot(gx, gy)
    cutoff = max(8., float(np.percentile(strength, 88)))
    # Pool gradients in local neighborhoods to reduce pixel stair-step bias.
    h, w = a.shape
    angles = []
    for y in range(0, h-7, 8):
        for x in range(0, w-7, 8):
            region = np.s_[y:y+8, x:x+8]
            keep = strength[region] >= cutoff
            if np.count_nonzero(keep) < 4:
                continue
            dx, dy = gx[region][keep], gy[region][keep]
            angle = -.5 * math.degrees(math.atan2(2*float(dx @ dy), float(dy @ dy - dx @ dx)))
            if abs(angle) <= 35:
                angles.append(angle)
    if len(angles) < 6:
        return None
    median = float(np.median(angles))
    return median if np.mean(np.abs(np.asarray(angles)-median) < 6) >= .70 else None
