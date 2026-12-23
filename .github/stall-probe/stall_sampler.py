"""Temporary CI measurement, run as root next to the tests: what every thread of a worker does while a
call handed to another thread is under way for longer than 0.25 s, and the state of the computer."""

import json
import os
import signal
import struct
import sys
import time
from pathlib import Path

OUT = Path(sys.argv[1])
SLOT = struct.Struct("dQQQ")
log = open(OUT / "sampler.jsonl", "a")
seen = {}
blocked = {}


def read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def threads(pid):
    rows = {}
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return rows
    for tid in tids:
        base = f"/proc/{pid}/task/{tid}"
        stat = read(f"{base}/stat").rsplit(")", 1)
        if len(stat) < 2:
            continue
        fields = stat[1].split()
        ran = read(f"{base}/schedstat").split() or [0, 0]
        rows[tid] = {
            "state": fields[0],
            "cpu": fields[36],
            "ran": int(ran[0]) / 1e9,
            "queued": int(ran[1]) / 1e9,
        }
    return rows


def details(pid, tid):
    base = f"/proc/{pid}/task/{tid}"
    kernel = [l.split("] ", 1)[-1].split("+")[0] for l in read(f"{base}/stack").splitlines()[:7]]
    return {
        "wchan": read(f"{base}/wchan"),
        "syscall": read(f"{base}/syscall").strip()[:60],
        "stack": kernel,
    }


def others():
    """Return the other processes that are blocked in the kernel, mostly the writers of the disk."""
    rows = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        stat = read(f"/proc/{pid}/stat")
        if stat and stat.rsplit(")", 1)[1].split()[0] == "D":
            rows.append([stat.split("(", 1)[1].rsplit(")", 1)[0], details(pid, pid)["stack"][:5]])
    return rows


def computer():
    row = {}
    for name in ("cpu", "io", "memory"):
        text = read(f"/proc/pressure/{name}")
        for line in text.splitlines():
            row[f"{name}_{line.split()[0]}"] = int(line.rsplit("total=", 1)[1]) / 1e6
    cpu = read("/proc/stat").splitlines()[0].split()
    row["idle"], row["iowait"], row["steal"] = (int(cpu[i]) / 100 for i in (4, 5, 8))
    memory = dict(l.split(":", 1) for l in read("/proc/meminfo").splitlines())
    for name in ("MemAvailable", "Dirty", "Writeback"):
        row[name] = int(memory[name].split()[0]) // 1024
    disk = {}
    for line in read("/proc/diskstats").splitlines():
        f = line.split()
        if f[2] in ("sda", "vda", "nvme0n1", "sdb"):
            disk[f[2]] = {
                "reads": int(f[3]),
                "writes": int(f[7]),
                "in_flight": int(f[11]),
                "busy": int(f[12]) / 1000,
            }
    row["disk"] = disk
    return row


def emit(kind, **values):
    log.write(json.dumps({"at": round(time.monotonic(), 2), "kind": kind, **values}) + "\n")
    log.flush()


def difference(old, new):
    return {
        k: round(new[k] - old[k], 2) for k in new if isinstance(new[k], (int, float)) and k in old
    }


started = computer()
emit("start", **started)
history = [(time.monotonic(), started)]
workers = {}
late = 0.0
while True:
    before = time.monotonic()
    time.sleep(0.05)
    now = time.monotonic()
    if now - before > 0.3:
        emit("sampler_late", s=round(now - before, 2))
    if now - history[-1][0] > 0.5:
        history.append((now, computer()))
        history = history[-20:]
    for path in OUT.glob("*.table"):
        name = path.stem
        pid = int(name.rsplit("-", 1)[1])
        if not os.path.exists(f"/proc/{pid}"):
            continue
        rows = threads(pid)
        previous = workers.get(name, {})
        workers[name] = rows
        for tid, row in rows.items():
            key = (name, tid)
            if row["state"] == "D":
                first = blocked.setdefault(key, now)
                if now - first > 0.15 and (key, first) not in seen:
                    seen[key, first] = True
                    emit("blocked", worker=name, tid=tid, main=tid == str(pid), **details(pid, tid))
            elif key in blocked:
                first = blocked.pop(key)
                if now - first > 0.15:
                    emit(
                        "unblocked",
                        worker=name,
                        tid=tid,
                        main=tid == str(pid),
                        s=round(now - first, 2),
                    )
        data = path.read_bytes()
        for i in range(0, len(data), SLOT.size):
            began, tid, is_db, sequence = SLOT.unpack_from(data, i)
            if not began:
                continue
            age = now - began
            for stage in (0.25, 1.0, 1.8):
                if age < stage or age > stage + 0.6 or (name, sequence, stage) in seen:
                    continue
                seen[name, sequence, stage] = True
                interesting = {}
                for t, row in rows.items():
                    old = previous.get(t, row)
                    ran, queued = row["ran"] - old["ran"], row["queued"] - old["queued"]
                    if (
                        t in (str(pid), str(tid))
                        or row["state"] in "DR"
                        or ran > 0.002
                        or queued > 0.002
                    ):
                        interesting[t] = {
                            "state": row["state"],
                            "cpu": row["cpu"],
                            "ran_ms": round(1000 * ran, 1),
                            "queued_ms": round(1000 * queued, 1),
                            **details(pid, t),
                        }
                then = next((h for h in history if h[0] >= began - 0.6), history[0])
                emit(
                    "stuck",
                    worker=name,
                    seq=sequence,
                    age=round(age, 2),
                    call="db" if is_db else "thread",
                    tid=tid,
                    main=pid,
                    threads=len(rows),
                    interesting=interesting,
                    others=others(),
                    computer=difference(then[1], computer())
                    | {
                        k: v
                        for k, v in computer().items()
                        if k in ("MemAvailable", "Dirty", "Writeback", "disk")
                    },
                )
                if stage == 1.0:
                    try:
                        os.kill(pid, signal.SIGUSR1)
                    except OSError:
                        pass
    if now - late > 60:
        late = now
        emit("minute", **difference(started, computer()), memory=computer()["MemAvailable"])
