"""Run all module suites, the baseline loopback and reference integrity checks."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    for folder in ("tests", "agent", "transport", "vision", "motion"):
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", folder,
                        "-p", "test_*.py", "-v"], cwd=ROOT, check=True, timeout=120)
    for script in ("tests/smoke_loopback.py", "tools/check_offline.py"):
        subprocess.run([sys.executable, script], cwd=ROOT, check=True, timeout=60)
    print("Full-chain checks passed (simulation; no hardware or paid model calls).")


if __name__ == "__main__":
    main()
