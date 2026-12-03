"""Offline safety & schema unit tests for combat_grapple_throw and combat_elbow_strike."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from actions.combat_elbow_strike import STAND_POSE, export_elbow_strike
from actions.combat_grapple_throw import export_grapple_throw


class TestCombatActions(unittest.TestCase):
    def _verify_d6a_safety(self, path: Path, expected_frames: int) -> None:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            cols = [c[1] for c in db.execute("PRAGMA table_info(ActionGroup)")]
            self.assertEqual(cols, ["Index", "Time", *(f"Servo{i}" for i in range(1, 19))])
            rows = list(db.execute('SELECT * FROM ActionGroup ORDER BY "Index"'))

        self.assertEqual(len(rows), expected_frames)
        # First and last frames must be exact neutral stand pose for safe transitions
        neutral = tuple(STAND_POSE[i] for i in range(1, 19))
        self.assertEqual(rows[0][2:], neutral)
        self.assertEqual(rows[-1][2:], neutral)

        for idx, row in enumerate(rows, 1):
            self.assertEqual(row[0], idx)
            self.assertIs(type(row[1]), int)
            self.assertGreaterEqual(row[1], 120)  # Avoid impossible instantaneous servo jumps
            servos = row[2:]
            # All 18 channels strictly inside safe mechanical bounds [100, 900]
            for s_idx, pulse in enumerate(servos, 1):
                self.assertGreaterEqual(pulse, 100, f"Servo{s_idx} too low: {pulse}")
                self.assertLessEqual(pulse, 900, f"Servo{s_idx} too high: {pulse}")
            # Rule 4.3.7 anti-crouch safety: knees (Servo3 & Servo11) stay upright at 500
            self.assertEqual(servos[2], 500)
            self.assertEqual(servos[10], 500)

    def test_grapple_throw_export_and_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = export_grapple_throw(Path(tmp) / "combat_grapple_throw.d6a")
            self._verify_d6a_safety(out, expected_frames=7)

    def test_elbow_strike_export_and_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = export_elbow_strike(Path(tmp) / "combat_elbow_strike.d6a")
            self._verify_d6a_safety(out, expected_frames=6)


if __name__ == "__main__":
    unittest.main()
