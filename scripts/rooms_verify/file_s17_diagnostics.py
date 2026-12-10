"""Keep product frame names and exception classes without retaining request data."""

import re
from collections import Counter, deque
from pathlib import Path


def error_sites(log_dir: Path) -> dict[str, dict[str, int]]:
    report = {}
    frame = re.compile(r'^\s+File ".+/backend/app/([\w./]+\.py)", line (\d+), in ([\w<>]+)$')
    kind = re.compile(r"^([\w.]+(?:Error|Exception)):")
    for path in sorted(log_dir.glob("*-*.log")):
        frames = deque(maxlen=3)
        errors = Counter()
        with path.open(errors="replace") as source:
            for line in source:
                if line.startswith("Traceback (most recent call last)"):
                    frames.clear()
                if entry := frame.match(line):
                    frames.append(":".join(entry.groups()))
                if exc := kind.match(line):
                    name = exc.group(1) + " " + " > ".join(frames)
                    errors[name] += 1
        if errors:
            report[path.stem] = dict(errors)
    return report
