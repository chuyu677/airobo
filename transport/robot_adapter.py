"""TonyPi action adapter for RobotEndpoint, to be configured on the robot.

Importing this module on Windows is safe; the hardware SDK is loaded only when
TonyPiActions is constructed on a configured TonyPi.
"""

from pathlib import Path
import math


class TonyPiActions:
    def __init__(self, action_map, action_dir="/home/pi/TonyPi/ActionGroups"):
        if not isinstance(action_map, dict):
            raise TypeError("action_map must be a dictionary")
        self.action_dir = Path(action_dir)
        self.action_map = dict(action_map)
        for intent, action in self.action_map.items():
            if intent == "hold" or not isinstance(action, str) or not action.isidentifier():
                raise ValueError("invalid action mapping")
            if not (self.action_dir / (action + ".d6a")).is_file():
                raise FileNotFoundError(action)
        import hiwonder.ActionGroupControl as action_control
        self.action_control = action_control

    def __call__(self, intent):
        if intent == "hold":
            return
        if intent not in self.action_map:
            raise ValueError("unmapped intent: " + intent)
        self.action_control.runActionGroup(
            self.action_map[intent], times=1, path=str(self.action_dir) + "/"
        )


def imu_posture(imu):
    """Conservative posture reading based on Fall_and_Stand.py axis convention."""
    if imu is None or len(imu) < 3:
        return {"state": "unknown", "tilt_deg": None}
    ax, _, az = imu[:3]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (ax, az)):
        return {"state": "unknown", "tilt_deg": None}
    angle = math.degrees(math.atan2(ax, az))
    if abs(angle) > 160:
        state = "fallen_back"
    elif abs(angle) < 10:
        state = "fallen_front"
    else:
        state = "unknown"
    return {"state": state, "tilt_deg": round(angle, 2)}


class TonyPiSensors:
    """Read raw camera/IMU interfaces; target detector is injected by the team."""

    def __init__(self, target_detector=None):
        import hiwonder.Camera as camera_sdk
        import hiwonder.ros_robot_controller_sdk as controller_sdk
        self.board = controller_sdk.Board()
        self.board.enable_reception()
        self.camera = camera_sdk.Camera()
        self.camera.camera_open()
        self.target_detector = target_detector

    def read(self):
        ok, image = self.camera.read()
        posture = imu_posture(self.board.get_imu())
        target = None
        if ok and self.target_detector is not None:
            target = self.target_detector(image)
        return {"image_available": bool(ok), **posture, "target": target}

    def close(self):
        self.camera.camera_close()
