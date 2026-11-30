"""Body attitude, local recovery and one non-blocking servo command per frame."""
import math
import sqlite3
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from motion.template_recovery import decide

ACTIONS = Path(__file__).resolve().parents[1] / "reference/TonyPi/ActionGroups"


def frames(name):
    uri = (ACTIONS / (name + ".d6a")).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute('SELECT * FROM ActionGroup ORDER BY "Index"').fetchall()
    return [(row[1] / 1000, dict(enumerate(row[2:], 1))) for row in rows]


@dataclass
class Reading:
    stamp: float
    acceleration: tuple
    joints: dict = field(default_factory=dict)  # id -> (sample time, measured pulse)
    head: tuple | None = None  # (older sample time, tilt pulse, pan pulse)
    camera: tuple | None = None  # (capture time, apparent roll degrees)


@dataclass
class Profile:
    # Axis convention: x supports the upright body, +z is prone (vendor example).
    gravity: float = 1.0
    upright_x_sign: int = 0  # 0 while the installation has not been calibrated
    tilt_center: int = 985
    pan_center: int = 1444
    camera_zero: float = 0.0
    camera_sign: int = 1
    # ID -> [pulses per degree of pitch, pulses per degree of roll].
    # Hardware mappings must be measured on the actual assembly.
    gains: dict = field(default_factory=dict)

    def __post_init__(self):
        if (not math.isfinite(self.gravity) or self.gravity <= 0
                or self.camera_sign not in (-1, 1) or self.upright_x_sign not in (-1, 0, 1)):
            raise ValueError("invalid gravity or camera_sign")
        if not math.isfinite(self.camera_zero) or not all(
                500 <= p <= 2500 for p in (self.tilt_center, self.pan_center)):
            raise ValueError("invalid camera calibration")
        self.gains = {int(k): tuple(v) for k, v in self.gains.items()}
        if any(not 1 <= k <= 18 or len(v) != 2 or
               not all(math.isfinite(x) and abs(x) <= 5 for x in v)
               for k, v in self.gains.items()):
            raise ValueError("invalid servo gain")


def attitude(reading, now, profile):
    if reading is None or not 0 <= now - reading.stamp <= .20:
        return None
    ax, ay, az = reading.acceleration
    g = math.hypot(ax, ay, az)
    if not .70 * profile.gravity <= g <= 1.30 * profile.gravity:
        return None
    if profile.upright_x_sign and ax * profile.upright_x_sign < -.5*g:
        return None
    pitch = math.degrees(math.atan2(az, math.hypot(ax, ay)))
    roll = math.degrees(math.atan2(ay, math.hypot(ax, az)))
    fused = False
    if reading.camera and reading.head:
        cam_time, angle = reading.camera
        head_time, tilt, pan = reading.head
        visual = profile.camera_sign * (angle - profile.camera_zero)
        if (0 <= now - cam_time <= .20 and 0 <= now - head_time <= .50
                and abs(tilt - profile.tilt_center) <= 50
                and abs(pan - profile.pan_center) <= 50 and abs(visual - roll) <= 12):
            roll = .8 * roll + .2 * visual
            fused = True
    return pitch, roll, fused


class Balance:
    def __init__(self, profile, send):
        self.profile, self.send = profile, send
        self.stand = frames("stand")[0][1]
        self.sequences = {s: frames("stand_up_" + s) for s in ("front", "back")}
        self.queue = deque()
        self.state = "unknown"
        self.candidate = None
        self.since = self.due = self.next_adjust = 0.0
        self.recovery_active = self.verify = False
        self.fault = None
        self.last_target = {}
        self.last_action = None
        self.angle_axes = [axis for i, axis in enumerate(("pitch", "roll"))
                           if any(g[i] != 0 for g in profile.gains.values())]
        self.timestamp = None

    def command(self, name, seconds, target):
        self.send(seconds, target)
        self.last_action, self.last_target = name, dict(target)

    def tick(self, reading, now):
        angles = attitude(reading, now, self.profile)
        fresh_joints = {} if reading is None else {
            k: pulse for k, (t, pulse) in reading.joints.items() if 0 <= now-t <= .5}
        error = max((abs(p - self.stand[k]) for k, p in fresh_joints.items()
                     if k in self.stand), default=None)
        if angles:
            p, r, fused = angles
            pose = ("front" if p > 72 else "back" if p < -72 else
                    "side" if abs(r) > 55 else "tilted" if max(abs(p), abs(r)) > 8
                    else "upright")
        else:
            p = r = None
            fused, pose = False, "unknown"
        missed_cycle = self.timestamp is not None and now - self.timestamp > .25
        if missed_cycle:
            self.candidate = None
        self.timestamp = now
        if pose != self.candidate:
            self.candidate, self.since = pose, now
        dwell = now - self.since

        if self.recovery_active:
            # Brief acceleration transients are normal during get-up. Loss of IMU is not.
            if missed_cycle or reading is None or now - reading.stamp > .20:
                self.fault = "control_loop_gap" if missed_cycle else "imu_unavailable"
                self.recovery_active = False
                self.queue.clear()
            elif now >= self.due:
                if self.queue:
                    seconds, target = self.queue.popleft()
                    self.command("get_up", seconds, target)
                    self.due = now + seconds
                else:
                    self.recovery_active = False
                    self.verify = True
                    self.verify_started = self.since = now
                    dwell = 0.
        if self.fault:
            self.state = "needs_assistance"
        elif self.recovery_active:
            self.state = "getting_up"
        elif self.verify:
            self.state = "verifying"
            if decide("stable" if pose == "upright" else "unstable", int(dwell*1000), True) == "ready":
                self.verify = False
                self.state = "ready"
            elif now - self.verify_started > 2.5:
                self.fault = "standing_unconfirmed"
                self.state = "needs_assistance"
        elif pose in self.sequences and dwell >= .5:
            self.queue = deque(self.sequences[pose])
            self.recovery_active = True
            self.due = now
            self.state = "getting_up"
        elif pose in ("upright", "tilted") and max(abs(p), abs(r)) < 35:
            needs_adjust = pose == "tilted" or (error is not None and error > 35)
            self.state = "balancing" if needs_adjust else "ready" if dwell >= .25 else "settling"
            # On returning to vertical, remove prior offsets exactly once.
            if now >= self.next_adjust and (needs_adjust or (self.last_action == "balance"
                                                             and self.last_target != self.stand)):
                target = self.stand.copy()
                # A loaded servo can sag away from its reference. Counter its
                # measured displacement in its own pulse coordinate system.
                # This needs no assumption about left/right mounting signs.
                if pose == "tilted":
                    for servo, measured in fresh_joints.items():
                        if servo in self.stand:
                            bias = max(-12, min(12, round(.25*(self.stand[servo]-measured))))
                            target[servo] += bias
                for servo, (kp, kr) in self.profile.gains.items():
                    bias = target[servo]-self.stand[servo]
                    delta = max(-35, min(35, bias+round(kp*p + kr*r))) if needs_adjust else 0
                    target[servo] = max(0, min(1000, self.stand[servo] + delta))
                self.command("balance", .18, target)
                self.next_adjust = now + .16
        else:
            self.state = pose
        return {"state": self.state, "fault": self.fault,
                "angle_feedback_axes": self.angle_axes,
                "pitch_deg": p, "roll_deg": r, "vision_used": fused,
                "joint_error_pulse": error, "action": self.last_action,
                "imu_age_ms": None if reading is None else round(1000*(now-reading.stamp), 1)}
