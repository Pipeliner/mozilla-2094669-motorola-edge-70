#!/usr/bin/env python3
"""Run the installed allocation probe and print its complete JSON report."""
import argparse
import json
import os
import subprocess
import sys
import time
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-s", "--serial", help="adb device serial when several are connected")
    args = parser.parse_args()
    adb = [os.environ.get("ADB", "adb")]
    if args.serial:
        adb.extend(["-s", args.serial])
    package = "org.example.edge70.aaudioprobe"
    run_id = uuid.uuid4().hex
    launch = subprocess.run(adb + ["shell", "am", "start", "-W", "-n", package + "/.ProbeActivity",
                                   "--ez", "run", "true", "--es", "run_id", run_id],
                            capture_output=True, text=True, timeout=30)
    if launch.returncode or "Error" in launch.stdout:
        sys.exit((launch.stderr + launch.stdout).strip())
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = subprocess.run(adb + ["exec-out", "run-as", package, "cat", "files/result.json"],
                                capture_output=True, timeout=5)
        if not result.returncode:
            try:
                report = json.loads(result.stdout)
            except (ValueError, UnicodeError):
                report = {}
            if report.get("runId") == run_id and report.get("status") in ("completed", "error"):
                print(json.dumps(report, indent=2))
                return int(report["status"] != "completed")
        time.sleep(0.25)
    sys.exit("No complete result for this run within 30 seconds. Check the app screen and adb connection.")


if __name__ == "__main__":
    sys.exit(main())
