"""PC telemetry, local policy and live arena view. Use --headless on a terminal."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
from pathlib import Path
import threading
import time

from agent.arena import load_poses, relative_xy, window
from agent.policy import choose
from transport.client import Link


def run(args, publish, stop):
    link = pending = origin = None
    pose_version = None
    poses = {}
    pose_status = "位置来源：未提供"
    next_decision = 0.
    samples = 0
    reconnect_at = 0.
    next_report = 0.
    if args.log:
        Path(args.log).parent.mkdir(parents=True, exist_ok=True)
    log = open(args.log, "a", encoding="utf-8") if args.log else nullcontext()
    with log as output, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            while not stop.is_set():
                now = time.monotonic()
                if args.poses:
                    try:
                        version = Path(args.poses).stat().st_mtime_ns
                        if version != pose_version:
                            poses = load_poses(args.poses)
                            pose_version = version
                            pose_status = "位置来源：人工文件 · " + time.strftime("%H:%M:%S")
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        poses, pose_version, pose_status = {}, None, "位置未知 · 输入文件无效"
                result = {"poses": poses, "pose_status": pose_status}
                try:
                    if link is None:
                        if now < reconnect_at:
                            stop.wait(.05)
                            continue
                        link = Link(args.host, args.port)
                    obs, rtt = link.poll()
                    if poses.get("self"):
                        result["poses"] = {**poses, "self": {**poses["self"], "posture": obs["state"]}}
                    result.update(observation=obs, rtt_ms=round(rtt, 2),
                                  relative_mm=relative_xy(poses), pc_time_s=now)
                    if pending is not None and pending.done():
                        try:
                            intent = pending.result()
                            if obs["session"] != origin["session"]:
                                result["decision"] = "discarded_session"
                            elif obs["capture_s"]-origin["capture_s"] > .30:
                                result["decision"] = "discarded_stale"
                            else:
                                result["ack"] = link.request(origin, intent)
                        except (ValueError, KeyError, TypeError, OSError) as exc:
                            result["policy_error"] = str(exc)
                        pending = None
                    if pending is None and now >= next_decision:
                        origin = obs
                        pending = pool.submit(choose, obs, poses.get("self"), args.model, args.endpoint)
                        next_decision = now + 1
                    result["summary"] = f'{obs["mode"]} · {obs["state"]} · RTT {rtt:.1f} ms'
                    samples += 1
                    if output:
                        print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
                    if args.samples and samples >= args.samples:
                        stop.set()
                except (OSError, ValueError, KeyError, ConnectionError) as exc:
                    if link:
                        link.close()
                    link = None
                    reconnect_at = time.monotonic() + .5
                    result["summary"] = f"遥测断开 · {exc}"
                publish(result)
                if now >= next_report:
                    print(result["summary"], flush=True)
                    next_report = now + 1
                stop.wait(max(0., .05-(time.monotonic()-now)))
        finally:
            if link:
                link.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--poses", help="watch a JSON file with manual field positions")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--model", help="optional installed Ollama model name")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434/api/chat")
    parser.add_argument("--log", help="append received observations and decision receipts as JSONL")
    args = parser.parse_args()
    stop = threading.Event()
    latest = {}
    def publish(value):
        nonlocal latest
        latest = value
    if args.headless:
        run(args, publish, stop)
    else:
        thread = threading.Thread(target=run, args=(args, publish, stop), daemon=True)
        thread.start()
        try:
            window(lambda: latest, stop)
        finally:
            stop.set()
            thread.join(5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
