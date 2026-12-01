"""Open-source humanoid balance & impact-recovery controller adapted for Hiwonder TonyPi.

Hardened against P1-P3 edge cases:
  1. Aligned with TonyPi's physical MPU6050 mounting frame (`Fall_and_Stand.py`:
     upright is `ax ~= +9.8, az ~= 0` where `atan2(ax, az) == 90 deg`; forward lean
     gives positive pitch, backward lean gives negative pitch).
  2. Strict finite & gravity-norm validation (`NaN`, `Inf`, `bool`, `(0,0,0)` dead sensor,
     or invalid `dt_s` return `mode="sensor_fault"` with safe neutral pulses).
  3. PD-only Ankle-Hip-Arm balance strategy (no integral windup) + knee-torque protection
     (`ID 3` and `ID 11` kept at neutral `500` to prevent LX-824HV knee burnout).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

# Neutral standing pulses from reference/TonyPi/ActionGroups/stand.d6a
STAND_NEUTRAL_PULSES: dict[int, int] = {
    1: 500, 2: 390, 3: 500, 4: 600, 5: 500, 6: 575, 7: 800, 8: 725,
    9: 500, 10: 610, 11: 500, 12: 400, 13: 500, 14: 425, 15: 200, 16: 275,
}


def _finite_num(v: Any) -> bool:
    return type(v) in (int, float) and math.isfinite(v)


@dataclass
class BalanceConfig:
    alpha: float = 0.96                  # Complementary filter gyro weight
    deadband_deg: float = 1.5            # Ignore micro-tilt to prevent servo buzz
    hip_strategy_deg: float = 12.0       # Engage hip+arm counter-swing above this tilt
    fall_cutoff_deg: float = 35.0        # Release balance torque & hand off to stand_up
    kp_ankle_pitch: float = 2.6          # Pulses per degree (1 pulse ~= 0.24 deg)
    kd_ankle_pitch: float = 0.35         # Pulses per (deg/s)
    kp_hip_pitch: float = 1.8
    kd_hip_pitch: float = 0.25
    kp_arm_pitch: float = 2.2            # Counter-balance arm swing on heavy shove
    kp_ankle_roll: float = 2.2
    kp_hip_roll: float = 1.4
    max_delta_pulse: int = 80            # Hard safety clamp (~19 deg max offset)
    max_slew_per_tick: int = 18          # Smooth servo commands to avoid current spikes
    pulse_min: int = 120
    pulse_max: int = 880


@dataclass
class ComplementaryIMUFilter:
    """Fuses TonyPi MPU6050 accel + gyro (`ax ~= +g` upright) into pitch & roll (deg)."""

    alpha: float = 0.96
    pitch_deg: float = 0.0
    roll_deg: float = 0.0
    _initialized: bool = False

    def reset(self) -> None:
        self.pitch_deg = 0.0
        self.roll_deg = 0.0
        self._initialized = False

    def update(
        self,
        ax: float,
        ay: float,
        az: float,
        gx_dps: float,
        gy_dps: float,
        dt_s: float,
    ) -> tuple[float, float]:
        # TonyPi Fall_and_Stand.py mounting: upright ax=+g, az=0 -> atan2(ax, az)=90 deg.
        # Forward tilt -> az > 0 -> angle < 90 -> pitch_deg > 0.
        # Backward tilt -> az < 0 -> angle > 90 -> pitch_deg < 0.
        accel_pitch = 90.0 - math.degrees(math.atan2(ax, az))
        accel_roll = math.degrees(math.atan2(ay, math.hypot(ax, az)))
        if not self._initialized or dt_s <= 0.0 or dt_s > 0.5:
            self.pitch_deg = accel_pitch
            self.roll_deg = accel_roll
            self._initialized = True
        else:
            self.pitch_deg = self.alpha * (self.pitch_deg + gy_dps * dt_s) + (1.0 - self.alpha) * accel_pitch
            self.roll_deg = self.alpha * (self.roll_deg + gx_dps * dt_s) + (1.0 - self.alpha) * accel_roll
        return round(self.pitch_deg, 2), round(self.roll_deg, 2)


@dataclass
class BalanceOutput:
    mode: str                            # "idle" | "ankle" | "hip_arm" | "fall_handoff" | "sensor_fault"
    pitch_deg: float
    roll_deg: float
    servo_targets: dict[int, int]        # Absolute bus servo pulse targets (ID -> 0..1000)


@dataclass
class TonyPiBalanceController:
    """Servo-safe PD Ankle-Hip-Arm balance controller for Hiwonder TonyPi."""

    config: BalanceConfig = field(default_factory=BalanceConfig)
    neutral: dict[int, int] = field(default_factory=lambda: dict(STAND_NEUTRAL_PULSES))
    imu_filter: ComplementaryIMUFilter = field(default_factory=ComplementaryIMUFilter)
    _prev_deltas: dict[int, int] = field(default_factory=dict)

    def _clamp_slew(self, servo_id: int, raw_delta: float) -> int:
        clamped = max(-self.config.max_delta_pulse, min(self.config.max_delta_pulse, int(round(raw_delta))))
        prev = self._prev_deltas.get(servo_id, 0)
        step = max(-self.config.max_slew_per_tick, min(self.config.max_slew_per_tick, clamped - prev))
        new_delta = prev + step
        self._prev_deltas[servo_id] = new_delta
        return new_delta

    def _apply_deltas(self, deltas: dict[int, int]) -> dict[int, int]:
        targets: dict[int, int] = {}
        for sid, base in self.neutral.items():
            d = deltas.get(sid, 0)
            targets[sid] = max(self.config.pulse_min, min(self.config.pulse_max, base + d))
        return targets

    def step(
        self,
        ax: Any,
        ay: Any,
        az: Any,
        gx_dps: Any = 0.0,
        gy_dps: Any = 0.0,
        dt_s: Any = 0.02,
    ) -> BalanceOutput:
        if not all(_finite_num(v) for v in (ax, ay, az, gx_dps, gy_dps, dt_s)) or float(dt_s) < 0.0:
            self.imu_filter.reset()
            self._prev_deltas.clear()
            return BalanceOutput(mode="sensor_fault", pitch_deg=0.0, roll_deg=0.0, servo_targets=dict(self.neutral))

        fax, fay, faz = float(ax), float(ay), float(az)
        norm = math.sqrt(fax * fax + fay * fay + faz * faz)
        if not math.isfinite(norm) or norm < 2.0 or norm > 40.0 or (abs(fax) < 1e-6 and abs(faz) < 1e-6):
            self.imu_filter.reset()
            self._prev_deltas.clear()
            return BalanceOutput(mode="sensor_fault", pitch_deg=0.0, roll_deg=0.0, servo_targets=dict(self.neutral))

        fgx, fgy, fdt = float(gx_dps), float(gy_dps), float(dt_s)
        pitch, roll = self.imu_filter.update(fax, fay, faz, fgx, fgy, fdt)

        # Emergency fall cutoff: stop fighting gravity so servos never overheat/burn
        if abs(pitch) >= self.config.fall_cutoff_deg or abs(roll) >= self.config.fall_cutoff_deg:
            self._prev_deltas.clear()
            return BalanceOutput(
                mode="fall_handoff",
                pitch_deg=pitch,
                roll_deg=roll,
                servo_targets=dict(self.neutral),
            )

        p_err = 0.0 if abs(pitch) <= self.config.deadband_deg else pitch
        r_err = 0.0 if abs(roll) <= self.config.deadband_deg else roll

        if p_err == 0.0 and r_err == 0.0:
            deltas = {sid: self._clamp_slew(sid, 0.0) for sid in (1, 2, 4, 5, 6, 9, 10, 12, 13, 14)}
            return BalanceOutput(mode="idle", pitch_deg=pitch, roll_deg=roll, servo_targets=self._apply_deltas(deltas))

        # PD Ankle Pitch (mirrored Left ID 2 vs Right ID 10; Knee IDs 3/11 stay untouched = 0!)
        u_ankle_p = -(self.config.kp_ankle_pitch * p_err + self.config.kd_ankle_pitch * fgy)
        u_hip_p = 0.0
        u_arm_p = 0.0
        mode = "ankle"

        if abs(pitch) >= self.config.hip_strategy_deg:
            mode = "hip_arm"
            u_hip_p = -(self.config.kp_hip_pitch * p_err + self.config.kd_hip_pitch * fgy)
            u_arm_p = self.config.kp_arm_pitch * p_err

        # Roll stabilization (Ankle Roll IDs 1/9 + Hip Roll IDs 5/13)
        u_ankle_r = -(self.config.kp_ankle_roll * r_err)
        u_hip_r = -(self.config.kp_hip_roll * r_err)

        raw = {
            1: u_ankle_r,
            9: u_ankle_r,
            2: u_ankle_p,
            10: -u_ankle_p,
            4: u_hip_p,
            12: -u_hip_p,
            5: u_hip_r,
            13: u_hip_r,
            6: u_arm_p,
            14: -u_arm_p,
        }
        deltas = {sid: self._clamp_slew(sid, val) for sid, val in raw.items()}
        return BalanceOutput(mode=mode, pitch_deg=pitch, roll_deg=roll, servo_targets=self._apply_deltas(deltas))
