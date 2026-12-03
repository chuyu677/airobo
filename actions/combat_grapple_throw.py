"""Custom combat action: 抱摔 (Grapple Throw / Hug-and-Twist Takedown).

Designed for SYSU 智境未来 Humanoid Robot Combat Rule 4.3.6 (+30 base / +90 Vision Mode
Innovative Action bonus) while respecting:
  - Rule 4.3.7: Legs remain upright (knees S3/S11 stay at 500; torso >= 180 mm).
  - Rule 4.3.1: Releases arms immediately after the throw so we don't get dragged down.

Joint polarity verified from reference/TonyPi/ActionGroups/{stand,catch_ball,bow,go_hand_up}.d6a:
  Left  arm: S6=Elbow (575 neutral, >800 tucked), S7=ShoulderRoll (800 neutral, <650 wide, >880 clamp),
             S8=ShoulderPitch (725 down, ~300 forward, ~200 high)
  Right arm: S14=Elbow (425 neutral, <200 tucked), S15=ShoulderRoll (200 neutral, >350 wide, <120 clamp),
             S16=ShoulderPitch (275 down, ~700 forward, ~800 high)
  Torso/Legs: S4/S12=HipPitch (600/400 neutral; +d/-d = lean forward), S1/S5/S9/S13=Roll (500 neutral)
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAND_D6A = ROOT / "reference" / "TonyPi" / "ActionGroups" / "stand.d6a"

# Neutral standing pose from reference/TonyPi/ActionGroups/stand.d6a (Servo1..Servo18)
STAND_POSE: dict[int, int] = {
    1: 500, 2: 390, 3: 500, 4: 600, 5: 500, 6: 575, 7: 800, 8: 725,
    9: 500, 10: 610, 11: 500, 12: 400, 13: 500, 14: 425, 15: 200, 16: 275,
    17: 500, 18: 500,
}

# Each stage is (name, duration_ms, {servo_id: target_pulse_override})
STAGES: list[tuple[str, int, dict[int, int]]] = [
    ("stand_ready", 180, {}),
    # 1. Spread both arms wide & reach forward to clear opponent's arms
    ("open_wide", 260, {6: 660, 7: 620, 8: 340, 14: 340, 15: 380, 16: 660}),
    # 2. Clamp inward + tuck elbows tightly around opponent torso with slight hip brace
    ("clamp_wrap", 240, {4: 640, 12: 360, 6: 820, 7: 890, 8: 310, 14: 180, 15: 110, 16: 690}),
    # 3. Lift slightly & shift weight right to unbalance opponent's left foot
    ("lift_shift_right", 260, {
        1: 535, 5: 535, 9: 535, 13: 535,
        4: 625, 12: 375,
        6: 830, 7: 890, 8: 230, 14: 170, 15: 110, 16: 770,
    }),
    # 4. Torque throw left-down (left shoulder drives down, right shoulder drives across-high)
    ("torque_throw_left", 260, {
        1: 455, 5: 455, 9: 455, 13: 455,
        4: 675, 12: 325,
        6: 830, 7: 880, 8: 550, 14: 170, 15: 120, 16: 750,
    }),
    # 5. Open arms immediately to release opponent and avoid simultaneous knockdown (Rule 4.3.1)
    ("release_clear", 250, {6: 650, 7: 660, 8: 460, 14: 350, 15: 340, 16: 540}),
    # 6. Return smoothly to neutral standing CoG
    ("stand_reset", 450, {}),
]


def build_rows() -> list[tuple[int, ...]]:
    rows: list[tuple[int, ...]] = []
    for idx, (_name, duration_ms, overrides) in enumerate(STAGES, 1):
        pose = dict(STAND_POSE)
        pose.update(overrides)
        rows.append((idx, duration_ms, *(pose[s] for s in range(1, 19))))
    return rows


def export_grapple_throw(output_path: Path | None = None) -> Path:
    rows = build_rows()
    output = output_path or (ROOT / "local" / "actions" / Path(__file__).with_suffix(".d6a").name)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with closing(sqlite3.connect(staging)) as db:
            with closing(sqlite3.connect(STAND_D6A.resolve().as_uri() + "?mode=ro", uri=True)) as ref:
                schema, = ref.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='ActionGroup'"
                ).fetchone()
            db.execute(schema)
            placeholders = ", ".join("?" for _ in rows[0])
            db.executemany(f"INSERT INTO ActionGroup VALUES ({placeholders})", rows)
            db.commit()
        os.replace(staging, output)
    finally:
        staging.unlink(missing_ok=True)
    print(f"{output.name}: {len(rows)} frames, {sum(r[1] for r in rows)} ms")
    return output


if __name__ == "__main__":
    export_grapple_throw()
