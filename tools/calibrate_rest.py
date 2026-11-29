"""Build a rest profile from a short upright, stationary, monitor-only JSONL log."""
import argparse
import json
import math
from pathlib import Path
from statistics import median


def estimate(rows, base):
    captures = {}
    sessions = set()
    for row in rows:
        obs = row["observation"]
        if obs["mode"] != "hardware-monitor":
            raise ValueError("use a stationary hardware-monitor recording")
        sessions.add(obs["session"])
        if obs.get("acceleration") and obs["imu_age_ms"] is not None and obs["imu_age_ms"] < 100:
            # Several telemetry polls may describe one physical IMU packet.
            # Older v1 logs predate the per-packet timestamp.
            captures[obs.get("imu_received_s", obs["seq"])] = obs
    data = list(captures.values())
    if len(sessions) != 1 or len(data) < 20 or data[-1]["capture_s"]-data[0]["capture_s"] < 1:
        raise ValueError("record at least one second and 20 samples in one connection")
    accel = [r["acceleration"] for r in data]
    norms = [math.hypot(*a) for a in accel]
    g = median(norms)
    sign = 1 if median(a[0] for a in accel) > 0 else -1
    if g <= 0 or any(not math.isfinite(n) or abs(n-g) > .10*g or a[0]*sign < .96*g
                     for a,n in zip(accel,norms)):
        raise ValueError("stand upright and keep still for this recording")
    result = dict(base, gravity=g, upright_x_sign=sign)
    heads = [r["head_pulses"] for r in data if r.get("head_pulses")]
    if len(heads) >= 15:
        tilt, pan = zip(*heads)
        if max(tilt)-min(tilt) > 25 or max(pan)-min(pan) > 25:
            raise ValueError("head moved during calibration")
        result.update(tilt_center=round(median(tilt)), pan_center=round(median(pan)))
        angles = [r["camera_roll_deg"] for r in data if r.get("head_pulses")
                  and r.get("camera_roll_deg") is not None]
        if len(angles) >= 15 and max(angles)-min(angles) <= 6:
            result["camera_zero"] = round(median(angles),2)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", type=Path, default=Path(__file__).resolve().parents[1] /
                        "motion/profile.example.json")
    args = parser.parse_args()
    with args.log.open(encoding="utf-8") as log:
        profile = estimate((json.loads(line) for line in log), json.loads(args.base.read_text()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(profile, f, indent=2)
    print(args.output)
