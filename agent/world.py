"""Relative match-state estimate from timestamped robot observations.

Coordinates: x right of the robot camera, z forward, metres. Unknown stays None.
"""

import math


class RelativeWorld:
    def __init__(self, focal_px=None, max_gap_ms=500):
        self.focal_px = focal_px
        self.max_gap_ms = max_gap_ms
        self.last = None
        self.previous = None

    def update(self, observation):
        timestamp = observation.get("capture_ms")
        if type(timestamp) is not int or timestamp < 0:
            raise ValueError("missing robot capture time")
        if self.last and observation.get("session") != self.last.get("session"):
            self.previous = self.last = None
        if self.last and timestamp < self.last["capture_ms"]:
            raise ValueError("decreasing capture time")
        target = observation.get("target") or {}
        distance = target.get("distance_m")
        offset = target.get("offset_px")
        x = z = bearing = None
        if target.get("visible") is True and isinstance(distance, (int, float)) \
                and not isinstance(distance, bool) and math.isfinite(distance) and distance > 0:
            z = float(distance)
            direct_x = target.get("x_m")
            if isinstance(direct_x, (int, float)) and not isinstance(direct_x, bool) \
                    and math.isfinite(direct_x):
                x = float(direct_x)
                bearing = math.degrees(math.atan2(x, z))
            elif self.focal_px and isinstance(offset, (int, float)) \
                    and not isinstance(offset, bool) and math.isfinite(offset):
                x = float(offset) * z / self.focal_px
                bearing = math.degrees(math.atan2(x, z))
        self.previous = self.last
        self.last = {"session": observation.get("session"), "capture_ms": timestamp,
                     "self_state": observation.get("state", "unknown"),
                     "self_tilt_deg": observation.get("tilt_deg"),
                     "target_x_m": x, "target_z_m": z,
                     "target_bearing_deg": bearing,
                     "opponent_yaw_deg": target.get("yaw_deg")}
        return self.summary()

    def summary(self):
        if self.last is None:
            return None
        result = dict(self.last)
        result["relative_vx_mps"] = None
        result["relative_vz_mps"] = None
        prior = self.previous
        if prior and prior["session"] == result["session"]:
            dt = result["capture_ms"] - prior["capture_ms"]
            if 0 < dt <= self.max_gap_ms:
                if result["target_x_m"] is not None and prior["target_x_m"] is not None:
                    result["relative_vx_mps"] = (result["target_x_m"] - prior["target_x_m"]) * 1000 / dt
                if result["target_z_m"] is not None and prior["target_z_m"] is not None:
                    result["relative_vz_mps"] = (result["target_z_m"] - prior["target_z_m"]) * 1000 / dt
        return result
