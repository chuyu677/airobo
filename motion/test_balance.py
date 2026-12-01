"""Offline unit tests for TonyPi PD Ankle-Hip-Arm balance controller."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from motion.balance_controller import STAND_NEUTRAL_PULSES, TonyPiBalanceController


class TestBalanceController(unittest.TestCase):
    def test_deadband_keeps_neutral_stance(self) -> None:
        ctrl = TonyPiBalanceController()
        # TonyPi upright mounting: ax ~= +9.8, az ~= 0 -> pitch ~= 0 deg
        out = ctrl.step(ax=9.8, ay=0.0, az=0.1, dt_s=0.02)
        self.assertEqual(out.mode, "idle")
        self.assertEqual(out.servo_targets, STAND_NEUTRAL_PULSES)

    def test_small_tilt_uses_ankle_strategy_and_protects_knees(self) -> None:
        ctrl = TonyPiBalanceController()
        # 6 deg forward lean in TonyPi frame: ax = g*cos(6), az = g*sin(6)
        rad = math.radians(6.0)
        out = ctrl.step(ax=9.8 * math.cos(rad), ay=0.0, az=9.8 * math.sin(rad), dt_s=0.02)
        self.assertEqual(out.mode, "ankle")
        self.assertGreater(out.pitch_deg, 0.0)
        # Knees (IDs 3 & 11) must stay at neutral to prevent servo burnout
        self.assertEqual(out.servo_targets[3], STAND_NEUTRAL_PULSES[3])
        self.assertEqual(out.servo_targets[11], STAND_NEUTRAL_PULSES[11])
        d_left = out.servo_targets[2] - STAND_NEUTRAL_PULSES[2]
        d_right = out.servo_targets[10] - STAND_NEUTRAL_PULSES[10]
        self.assertEqual(d_left, -d_right)
        self.assertNotEqual(d_left, 0)

    def test_medium_impact_engages_hip_and_arm_counterbalance(self) -> None:
        ctrl = TonyPiBalanceController()
        rad = math.radians(18.0)
        out = ctrl.step(ax=9.8 * math.cos(rad), ay=0.0, az=9.8 * math.sin(rad), dt_s=0.02)
        self.assertEqual(out.mode, "hip_arm")
        self.assertNotEqual(out.servo_targets[4], STAND_NEUTRAL_PULSES[4])
        self.assertNotEqual(out.servo_targets[6], STAND_NEUTRAL_PULSES[6])
        self.assertEqual(out.servo_targets[3], STAND_NEUTRAL_PULSES[3])

    def test_severe_tilt_triggers_fall_handoff_to_protect_servos(self) -> None:
        ctrl = TonyPiBalanceController()
        rad = math.radians(45.0)
        out = ctrl.step(ax=9.8 * math.cos(rad), ay=0.0, az=9.8 * math.sin(rad), dt_s=0.02)
        self.assertEqual(out.mode, "fall_handoff")
        self.assertEqual(out.servo_targets, STAND_NEUTRAL_PULSES)

    def test_nan_inf_and_zero_imu_return_sensor_fault_safely(self) -> None:
        ctrl = TonyPiBalanceController()
        for bad in (
            (float("nan"), 0.0, 9.8),
            (float("inf"), 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (True, 0.0, 9.8),
        ):
            out = ctrl.step(*bad, dt_s=0.02)
            self.assertEqual(out.mode, "sensor_fault")
            self.assertEqual(out.servo_targets, STAND_NEUTRAL_PULSES)


if __name__ == "__main__":
    unittest.main()
