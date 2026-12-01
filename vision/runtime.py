"""Robot-local AprilTag acquisition, independent of motion and TCP threads."""
import copy
import json
import math
from pathlib import Path
import threading
import time


def unknown_target():
    return dict(visible=False, offset_px=None, distance_m=None, yaw_deg=None)


class CameraSource:
    def __init__(self, device=0, width=640, height=480):
        import cv2
        self.camera = cv2.VideoCapture(device)
        if not self.camera.isOpened():
            self.camera.release()
            raise OSError("camera could not be opened")
        self.camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)

    def read(self):
        return self.camera.read()

    def close(self):
        self.camera.release()


class LatestVision:
    def __init__(self, detector, source_factory, max_age_s=.5):
        self.detector = detector
        self.source_factory = source_factory
        self.max_age_s = max_age_s
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._worker = None
        self._target = unknown_target()
        self._received = None
        self._sequence = 0
        self._error = None

    def process(self, frame, received_s=None):
        # Timestamp receipt BEFORE detection, so slow detection cannot refresh old data.
        received_s = time.monotonic() if received_s is None else received_s
        target = self.detector(frame)
        json.dumps(target, allow_nan=False)
        if not isinstance(target, dict) or type(target.get("visible")) is not bool:
            raise ValueError("invalid target observation")
        if target["visible"]:
            for key in ("offset_px", "distance_m"):
                value = target.get(key)
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError("invalid target position")
            if target["distance_m"] <= 0:
                raise ValueError("invalid target distance")
        with self._lock:
            self._target = copy.deepcopy(target)
            self._received = received_s
            self._sequence += 1
            self._error = None

    def snapshot(self):
        with self._lock:
            age = time.monotonic() - self._received if self._received is not None else None
            fresh = age is not None and 0 <= age <= self.max_age_s and self._error is None
            return dict(target=copy.deepcopy(self._target) if fresh else unknown_target(),
                        target_frame_id=self._sequence,
                        vision_age_ms=round(age * 1000, 2) if age is not None else None,
                        vision_status="fresh" if fresh else (self._error or "stale"))

    def start(self):
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def _run(self):
        source = None
        try:
            source = self.source_factory()
            while not self._stop.is_set():
                try:
                    ok, frame = source.read()
                    received = time.monotonic()
                    if not ok:
                        raise OSError("camera read failed")
                    self.process(frame, received)
                except Exception as exc:
                    with self._lock:
                        self._error = type(exc).__name__
                        self._target = unknown_target()
                self._stop.wait(.02)
        except Exception as exc:
            with self._lock:
                self._error = type(exc).__name__
        finally:
            if source is not None:
                source.close()

    def close(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=1)


class SimulatedVision:
    """Explicit synthetic target fixture; never selected automatically for hardware."""
    def __init__(self):
        self.sequence = 0

    def start(self):
        pass

    def snapshot(self):
        self.sequence += 1
        return dict(target=dict(visible=True, offset_px=0, distance_m=.2, yaw_deg=None),
                    target_frame_id=self.sequence, vision_age_ms=0, vision_status="synthetic")

    def close(self):
        pass


def apriltag_vision(config_path):
    from vision.apriltag_target import AprilTagTarget
    config_path = Path(config_path)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    tag_id, size = config.get("tag_id"), config.get("tag_size_m")
    if type(tag_id) is not int or tag_id < 0:
        raise ValueError("AprilTag tag_id must be specified explicitly")
    if type(size) not in (int, float) or not math.isfinite(size) or size <= 0:
        raise ValueError("AprilTag tag_size_m must be a measured positive length")
    calibration = config.get("calibration_npz")
    if not isinstance(calibration, str) or not calibration:
        raise ValueError("calibration_npz is required")
    path = Path(calibration)
    if not path.is_absolute():
        path = config_path.parent / path
    width, height = config.get("image_width"), config.get("image_height")
    if type(width) is not int or type(height) is not int or min(width, height) <= 0:
        raise ValueError("image_width/image_height must match the calibration resolution")
    detector = AprilTagTarget(path, size, tag_id=tag_id, image_size=(width, height))
    return LatestVision(detector, lambda: CameraSource(config.get("camera", 0), width, height))
