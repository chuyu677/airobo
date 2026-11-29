"""Start both normal entry points with demo sensors and check telemetry through recovery."""
import asyncio
import json
from pathlib import Path
import re
import statistics
import sys
import tempfile


async def main():
    server = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-m", "transport.robot", "--port", "0",
        stdout=asyncio.subprocess.PIPE)
    client = None
    try:
        line = await asyncio.wait_for(server.stdout.readline(), 10)
        match = re.search(rb", (\d+)\)", line)
        if not match:
            raise RuntimeError(f"Robot failed to start: {line!r}")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp, "trace.jsonl")
            poses = Path(tmp, "arena.json")
            arena = json.loads(Path("fixtures/arena.json").read_text())
            poses.write_text(json.dumps(arena))
            client = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "agent.harness", "--headless", "--port",
                match[1].decode(), "--samples", "235", "--poses", str(poses),
                "--log", str(log))
            for _ in range(80):
                if log.exists() and log.stat().st_size > 0:
                    break
                await asyncio.sleep(.05)
            arena["peer"]["y_mm"] += 100
            poses.write_text(json.dumps(arena))
            if await asyncio.wait_for(client.wait(), 30):
                raise RuntimeError("Harness failed")
            records = [json.loads(s) for s in log.read_text(encoding="utf-8").splitlines()]
            states = [s["observation"]["state"] for s in records]
            required = ["balancing", "getting_up", "verifying", "ready"]
            index = 0
            for state in states:
                if index < len(required) and state == required[index]:
                    index += 1
            assert len(records) == 235 and index == len(required), set(states)
            assert records[0]["relative_mm"] == [500, 400]
            assert records[-1]["relative_mm"] == [500, 500]
            rtts = sorted(s["rtt_ms"] for s in records)
            acks = sum(s.get("ack", {}).get("status") == "accepted" for s in records)
            assert acks > 0
            print(f"{len(rtts)} polls; {acks} receipts; loopback RTT "
                  f"median {statistics.median(rtts):.2f} ms, P95 {rtts[int(.95*len(rtts))]:.2f} ms")
    finally:
        for proc in (client, server):
            if proc is not None and proc.returncode is None:
                proc.terminate()
                await proc.wait()


if __name__ == "__main__":
    asyncio.run(main())
