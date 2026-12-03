"""Custom combat action: 近身连环肘击 (Close-Range Double Elbow Strike).

Why elbow strikes outperform straight punches on TonyPi:
  - Bending the elbow tight (S6 ~= 840 / S14 ~= 160) shortens the moment arm, delivering
    higher impact torque with much lower backward reaction force (prevents self-tipping).
  - Keeps legs upright (knees S3/S11 = 500, compliant with Rule 4.3.7 >= 180 mm).
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAND_D6A = ROOT / "reference" / "TonyPi" / "ActionGroups" / "stand.d6a"

STAND_POSE: dict[int, int] = {
    1: 500, 2: 390, 3: 500, 4: 600, 5: 500, 6: 575, 7: 800, 8: 725,
    9: 500, 10: 610, 11: 500, 12: 400, 13: 500, 14: 425, 15: 200, 16: 275,
    17: 500, 18: 500,
}

# Each stage is (name, duration_ms, {servo_id: target_pulse_override})
STAGES: list[tuple[str, int, dict[int, int]]] = [
    ("stand_ready", 160, {}),
    # 1. Chamber right elbow tight at chest height while left arm stays in guard
    ("chamber_right_elbow", 200, {
        6: 780, 7: 820, 8: 440,
        14: 160, 15: 340, 16: 680,
    }),
    # 2. Right elbow horizontal smash across centerline + subtle forward hip drive
    ("smash_right_elbow", 180, {
        1: 475, 5: 475, 9: 475, 13: 475,
        4: 645, 12: 355,
        6: 780, 7: 820, 8: 460,
        14: 150, 15: 115, 16: 640,
    }),
    # 3. Chamber left elbow tight at chest height while right arm returns to guard
    ("chamber_left_elbow", 200, {
        6: 840, 7: 660, 8: 320,
        14: 220, 15: 180, 16: 560,
    }),
    # 4. Left elbow horizontal smash across centerline + subtle forward hip drive
    ("smash_left_elbow", 180, {
        1: 525, 5: 525, 9: 525, 13: 525,
        4: 645, 12: 355,
        6: 850, 7: 885, 8: 360,
        14: 220, 15: 180, 16: 540,
    }),
    # 5. Return smoothly to neutral standing CoG
    ("stand_reset", 380, {}),
]


def build_rows() -> list[tuple[int, ...]]:
    rows: list[tuple[int, ...]] = []
    for idx, (_name, duration_ms, overrides) in enumerate(STAGES, 1):
        pose = dict(STAND_POSE)
        pose.update(overrides)
        rows.append((idx, duration_ms, *(pose[s] for s in range(1, 19))))
    return rows


def export_elbow_strike(output_path: Path | None = None) -> Path:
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
    export_elbow_strike()
