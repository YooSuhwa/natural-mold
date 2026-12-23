#!/usr/bin/env bash
set -u
here="$(cd "$(dirname "$0")" && pwd)"
export STALL_PROBE_DIR=/tmp/stall-probe
mkdir -p "$STALL_PROBE_DIR"
uname -r
nproc
free -m
lscpu | grep -E 'Model name|Hypervisor|Steal'
df -hT / /tmp /dev/shm
grep -E ' / | /mnt | /tmp ' /proc/mounts
grep -H . /sys/block/*/queue/scheduler
sudo nice -n -10 python3 -I "$here/stall_sampler.py" "$STALL_PROBE_DIR" &
sleep 1
PYTHONPATH="$here" PYTEST_ADDOPTS="-p stall_probe" \
  bash scripts/run-isolated-command.sh --cwd backend -- \
  uv run python ../scripts/run_coverage_gate.py backend --workers 4 \
  --shard 3 --artifact "$RUNNER_TEMP/backend-unit-3"
echo "PROBE the tests ended with $?"
sudo pkill -f stall_sampler.py
python3 -I "$here/stall_report.py" "$STALL_PROBE_DIR" 30
