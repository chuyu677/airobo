"""Summarize a JSONL decision-loop log: python agent/analyze_log.py run.jsonl"""

import argparse
import json
import math
from collections import Counter
from pathlib import Path


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def summarize(rows):
    events = Counter()
    statuses = Counter()
    intents = Counter()
    accept = []
    total = []
    ages = []
    for row in rows:
        if isinstance(row, dict) and row.get("event") in {"connected", "disconnected"}:
            events[row["event"]] += 1
            continue
        if not isinstance(row, dict) or row.get("status") not in {
            "completed", "rejected", "interrupted"
        }:
            raise ValueError("invalid log row")
        statuses[row["status"]] += 1
        intents[row["intent"]] += 1
        for name, destination in (("accept_latency_ms", accept),
                                  ("total_latency_ms", total),
                                  ("robot_observation_age_ms", ages)):
            value = row.get(name)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("invalid " + name)
            destination.append(value)
    return {"events": dict(events), "rounds": len(accept), "statuses": dict(statuses), "intents": dict(intents),
            "accept_p50_ms": percentile(accept, .5),
            "accept_p95_ms": percentile(accept, .95),
            "total_p95_ms": percentile(total, .95),
            "observation_age_p95_ms": percentile(ages, .95)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.log.read_text(encoding="utf-8").splitlines() if line]
    print(json.dumps(summarize(rows), ensure_ascii=False, sort_keys=True, indent=2))
