"""将参考姿态编排为独立动作，供评审时生成。全程只操作本地文件。"""

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "reference" / "TonyPi" / "ActionGroups"


def export_action(script_path, keyframes):
    if not keyframes:
        raise ValueError("动作至少需要一帧")
    servo_columns = ", ".join(f"Servo{i}" for i in range(1, 19))
    rows = []
    for index, (action, source_index, duration) in enumerate(keyframes, 1):
        if not action.isidentifier() or type(duration) is not int or duration <= 0:
            raise ValueError(f"第 {index} 行的动作名或时长无效")
        source = (LIBRARY / f"{action}.d6a").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source, uri=True)) as db:
            pose = db.execute(
                f'SELECT {servo_columns} FROM ActionGroup WHERE "Index" = ?',
                (source_index,),
            ).fetchone()
        if pose is None:
            raise ValueError(f"{action} 中找不到第 {source_index} 帧")
        rows.append((index, duration, *pose))

    output = ROOT / "local" / "actions" / Path(script_path).with_suffix(".d6a").name
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with closing(sqlite3.connect(staging)) as db:
            with closing(sqlite3.connect((LIBRARY / "stand.d6a").as_uri() + "?mode=ro",
                                         uri=True)) as ref:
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
    print(f"{output.name}: {len(rows)} frames, {sum(row[1] for row in rows)} ms")
