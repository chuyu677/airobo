"""Local robot service. Run: python -m transport.robot"""
import argparse
import asyncio
import json
import math
import socket
import time
import uuid
from collections import OrderedDict
from pathlib import Path

from motion.balance import Balance, Profile
from motion.sources import Demo, Hardware


def encode(message):
    return (json.dumps(message, allow_nan=False, separators=(",", ":")) + "\n").encode()


class Robot:
    def __init__(self, source, profile, mode):
        self.source = source
        self.balance = Balance(profile, source.send)
        self.mode = mode
        self.seq = 0
        self.latest = {}
        self.last_steady = -math.inf

    async def control(self):
        while True:
            started = time.monotonic()
            reading = self.source.sample(started)
            now = time.monotonic()
            data = self.balance.tick(reading, now)
            self.seq += 1
            norm = math.hypot(*reading.acceleration) if reading else None
            self.latest = dict(data, seq=self.seq, capture_s=now, mode=self.mode,
                               imu_received_s=reading.stamp if reading else None,
                               gravity_norm=norm if norm is not None and math.isfinite(norm) else None,
                               acceleration=list(reading.acceleration) if norm is not None
                               and math.isfinite(norm) else None,
                               joints={k: v for k, (t, v) in reading.joints.items()
                                       if now-t <= .5} if reading else {},
                               camera_roll_deg=reading.camera[1] if reading and reading.camera
                               and now-reading.camera[0] <= .20 else None,
                               head_pulses=reading.head[1:] if reading and reading.head
                               and now-reading.head[0] <= .5 else None)
            await asyncio.sleep(max(0., .02 - (time.monotonic()-started)))

    async def serve(self, reader, writer):
        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        session = uuid.uuid4().hex
        observed, receipts = OrderedDict(), OrderedDict()
        last_id = -1
        try:
            while line := await asyncio.wait_for(reader.readline(), 5):
                msg = json.loads(line)
                if not isinstance(msg, dict) or msg.get("v") != 1:
                    break
                kind = msg.get("type")
                if kind == "poll":
                    obs = self.latest.copy()
                    if not obs:
                        break
                    observed[obs["seq"]] = obs["capture_s"]
                    if len(observed) > 64:
                        observed.popitem(last=False)
                    reply = dict(type="observation", session=session, **obs)
                elif kind == "request" and msg.get("session") == session:
                    rid, seq = msg.get("id"), msg.get("seq")
                    if type(rid) is not int or type(seq) is not int:
                        break
                    if rid in receipts:
                        reply = receipts[rid]
                    else:
                        now = time.monotonic()
                        reason = None
                        if rid <= last_id:
                            reason = "old_request"
                        elif now - observed.get(seq, -math.inf) > .30:
                            reason = "expired"
                        elif msg.get("intent") not in ("observe", "steady"):
                            reason = "unknown_intent"
                        elif msg["intent"] == "steady":
                            if self.balance.state != "ready":
                                reason = "local_control"
                            elif now - self.last_steady < 1.0:
                                reason = "cooldown"
                            else:
                                self.balance.command("steady", .40, self.balance.stand)
                                self.last_steady = now
                        last_id = max(last_id, rid)
                        reply = dict(type="ack", id=rid, seq=seq, session=session,
                                     status="rejected" if reason else "accepted", reason=reason)
                        receipts[rid] = reply
                        if len(receipts) > 64:
                            receipts.popitem(last=False)
                else:
                    break
                writer.write(encode(dict(v=1, **reply)))
                await asyncio.wait_for(writer.drain(), .5)
        except (ValueError, ConnectionError, TimeoutError, RecursionError):
            pass
        finally:
            writer.close()


async def run(args):
    profile = Profile(**(json.loads(Path(args.profile).read_text(encoding="utf-8"))
                         if args.profile else {}))
    if args.arm and not args.hardware:
        raise ValueError("--arm requires --hardware")
    source = Hardware(profile, args.arm, args.camera) if args.hardware else Demo()
    mode = ("hardware-armed" if args.arm else "hardware-monitor") if args.hardware else "demo"
    robot = Robot(source, profile, mode)
    try:
        async with await asyncio.start_server(robot.serve, args.bind, args.port, limit=4096) as srv:
            print(f"robot {mode} {srv.sockets[0].getsockname()}", flush=True)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(robot.control())
                tasks.create_task(srv.serve_forever())
    finally:
        source.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--arm", action="store_true", help="enable physical servo writes")
    parser.add_argument("--camera", type=int, help="V4L2 device index for optional roll estimation")
    parser.add_argument("--profile", help="JSON calibration file")
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass
