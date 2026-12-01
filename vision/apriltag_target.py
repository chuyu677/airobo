"""Optional on-robot AprilTag acquisition using the bundled Hiwonder detector.

Requires the opponent's tag ID and physical edge length. No tag is assumed to
exist in the current competition; obtain these from the team/organizer first.
"""

import numpy as np


class AprilTagTarget:
    def __init__(self, calibration_npz, tag_size_m, tag_id=None, detector=None):
        if tag_size_m <= 0:
            raise ValueError("tag_size_m must be positive")
        with np.load(calibration_npz) as data:
            camera = data["mtx_array"]
        if camera.shape != (3, 3):
            raise ValueError("invalid camera calibration")
        self.intrinsics = tuple(float(x) for x in (camera[0, 0], camera[1, 1],
                                                  camera[0, 2], camera[1, 2]))
        self.tag_size_m = tag_size_m
        self.tag_id = tag_id
        if detector is None:
            import hiwonder.apriltag as apriltag
            detector = apriltag.Detector()
        self.detector = detector

    def __call__(self, bgr_image):
        if not isinstance(bgr_image, np.ndarray) or bgr_image.ndim != 3 or bgr_image.shape[2] != 3:
            raise ValueError("expected BGR image")
        gray = np.clip(np.dot(bgr_image[..., ::-1], [0.299, 0.587, 0.114]), 0, 255).astype(np.uint8)
        candidates = [d for d in self.detector.detect(gray)
                      if self.tag_id is None or d.tag_id == self.tag_id]
        if not candidates:
            return {"visible": False, "offset_px": None, "distance_m": None,
                    "yaw_deg": None, "x_m": None}
        detection = max(candidates, key=lambda d: d.decision_margin)
        pose, _, error = self.detector.detection_pose(
            detection, self.intrinsics, tag_size=self.tag_size_m)
        z = float(pose[2, 3])
        x = float(pose[0, 3])
        if not np.isfinite(x) or not np.isfinite(z) or z <= 0:
            return {"visible": False, "offset_px": None, "distance_m": None,
                    "yaw_deg": None, "x_m": None}
        return {"visible": True,
                "offset_px": float(detection.center[0] - (bgr_image.shape[1] - 1) / 2),
                "distance_m": z, "x_m": x, "yaw_deg": None,
                "tag_id": int(detection.tag_id), "pose_error": float(error)}
