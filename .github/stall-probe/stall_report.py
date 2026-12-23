"""Temporary CI measurement: print what stall_probe.py and stall_sampler.py recorded."""

import json
import sys
from collections import Counter
from pathlib import Path

OUT = Path(sys.argv[1])
MOST = int(sys.argv[2]) if len(sys.argv) > 2 else 25


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.startswith("{")]


workers = {f.stem: rows(f) for f in sorted(OUT.glob("gw*.jsonl"))}
sampler = rows(OUT / "sampler.jsonl") if (OUT / "sampler.jsonl").exists() else []
calls = [(w, r) for w, rs in workers.items() for r in rs if r["kind"] in ("db", "thread")]
own = [(w, r) for w, r in calls if r["s"] - r["gc"] > 0.3]
print(
    f"PROBE calls to another thread over 0.3 s: {len(calls)}, without garbage collection: {len(own)}, over 1 s: {sum(r['s'] - r['gc'] > 1 for _, r in own)}, over 2 s: {sum(r['s'] - r['gc'] > 2 for _, r in own)}"
)
print(
    "PROBE where the time went:",
    dict(
        Counter(
            max(("waited_for_thread", "ran", "waited_for_loop"), key=lambda k: r[k] or 0)
            + f" ({r['kind']})"
            for _, r in own
        )
    ),
)
for w, r in sorted(own, key=lambda x: -x[1]["s"])[:MOST]:
    print("PROBE call", w.split("-")[0], json.dumps(r))
for w, rs in workers.items():
    for r in rs:
        if r["kind"] == "inspection":
            print("PROBE inspection", w.split("-")[0], json.dumps(r))
        if r["kind"] == "end":
            print("PROBE end", w, json.dumps(r))
gc = [r for rs in workers.values() for r in rs if r["kind"] == "gc"]
print(
    f"PROBE garbage collections over 0.3 s: {len(gc)}, in tests {sum(bool(r['node']) for r in gc)}, over 1 s: {sum(r['s'] > 1 for r in gc)}, longest {max((r['s'] for r in gc), default=0)} s"
)
kinds = Counter(r["kind"] for r in sampler)
print("PROBE sampler", dict(kinds))
long = [r for r in sampler if r["kind"] == "unblocked"]
print(
    f"PROBE threads blocked in the kernel over 0.15 s: {len(long)}, over 1 s: {sum(r['s'] > 1 for r in long)}, longest {max((r['s'] for r in long), default=0)} s"
)
stacks = Counter(" < ".join(r["stack"][:6]) for r in sampler if r["kind"] == "blocked")
for s, n in stacks.most_common(12):
    print("PROBE blocked", n, s)
stuck = {(w, r["seq"]) for w, r in own}
shown = 0
for r in sorted(
    (r for r in sampler if r["kind"] == "stuck" and (r["worker"], r["seq"]) in stuck),
    key=lambda r: (-r["age"], r["at"]),
):
    if shown == MOST:
        break
    shown += 1
    print("PROBE stuck", json.dumps(r))
for r in sampler:
    if r["kind"] in ("minute", "start", "sampler_late"):
        print("PROBE", json.dumps(r))
for f in sorted(OUT.glob("*.stacks")):
    text = f.read_text()
    print(f"PROBE stacks {f.stem}: {len(text)} characters")
    print(text[:3500])
