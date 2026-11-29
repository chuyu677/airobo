"""Verify the robot snapshot and inspect one action without loading the SDK."""

import argparse
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "reference"


def verify_reference():
    entries = (REFERENCE / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    for entry in entries:
        expected, name = entry.split("  ", 1)
        actual = hashlib.sha256((REFERENCE / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Checksum mismatch: {name}")
    print(f"Reference files verified: {len(entries)}")


def inspect_action(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        columns = [col[1] for col in db.execute("PRAGMA table_info(ActionGroup)")]
        servos = [f"Servo{i}" for i in range(1, len(columns) - 1)]
        if not servos or columns != ["Index", "Time", *servos]:
            raise ValueError(f"Unrecognized ActionGroup columns: {columns}")
        frames = list(db.execute('SELECT * FROM ActionGroup ORDER BY "Index"'))
    if not frames or any(type(row[1]) is not int or row[1] <= 0 for row in frames):
        raise ValueError("Expected at least one frame and positive integer durations")
    print(f"{path.name}: {len(frames)} frames, {sum(row[1] for row in frames)} ms, "
          f"{len(servos)} servo channels")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--action", default="wave", help="Reference action name")
    group.add_argument("--file", type=Path, help="Path to a custom .d6a file")
    args = parser.parse_args()
    try:
        verify_reference()
        inspect_action(args.file or REFERENCE / "TonyPi" / "ActionGroups" / f"{args.action}.d6a")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
