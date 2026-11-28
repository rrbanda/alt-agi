"""Disable the recurring orb-sched-fixture test job after verification.

Usage: python examples/disable_sched_fixture.py

Run this after Stage B scheduler verification to prevent continuous
accumulation of synthetic records and unnecessary model token usage.
The job id is 'orb-sched-fixture' registered with the maas-test Hermes profile.
"""
import subprocess
import sys

result = subprocess.run(
    [
        "hermes", "-p", "maas-test",
        "-z",
        "Remove the cron job named 'orb-sched-fixture' if it exists. "
        "Use the cronjob tool with action='remove' and name='orb-sched-fixture'. "
        "If it does not exist, say so. Do not create any new jobs.",
    ],
    capture_output=True,
    text=True,
    timeout=120,
)
print(result.stdout or result.stderr)
sys.exit(result.returncode)
