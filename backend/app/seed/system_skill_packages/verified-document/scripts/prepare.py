"""Read a bounded draft. The host supplies the isolated renderer after approval."""
import argparse
import json
import os
import re
from pathlib import Path

parser=argparse.ArgumentParser()
parser.add_argument("--input",required=True)
source=parser.parse_args().input
if source in (
    "examples/report.json",
    "examples/form.json",
    "examples/sheet.json",
    "examples/slides.json",
):
    path=Path(__file__).resolve().parents[1]/source
elif re.fullmatch(r"\.moldy-work/[a-zA-Z0-9_-]{1,64}\.json",source):
    path=Path(os.environ["OUTPUTS_DIR"])/source
else:
    raise SystemExit("작업 폴더 안의 초안을 선택해 주세요.")
if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
    raise SystemExit("초안 파일을 읽을 수 없습니다.")
with path.open("rb") as f:
    raw=f.read(24577)
if len(raw)>24576:
    raise SystemExit("초안이 24 KiB를 넘습니다.")
print(json.dumps(json.loads(raw.decode("utf-8-sig")),ensure_ascii=False))
