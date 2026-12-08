#!/usr/bin/env bash
# worktree-setup.sh — git worktree 진입 후 1회 실행.
#
# 매번 .env 를 따로 만들지 않도록 main checkout 의 backend/.env 를 symlink
# 로 연결한다. main 의 .env 가 ground truth — JWT_SECRET / ENCRYPTION_KEYS
# / DATABASE_URL 이 같아야 세션 공유 + 기존 credential 복호화가 정상이다.
#
# 사용 예 (worktree 안에서):
#   bash scripts/worktree-setup.sh
#
# 멱등 — 여러 번 실행해도 안전.

set -euo pipefail

# 현재 cwd 가 git worktree 인지 확인
toplevel=$(git rev-parse --show-toplevel 2>/dev/null || true)
if [[ -z "$toplevel" ]]; then
  echo "✗ git repository 가 아닙니다. cwd 를 worktree 안으로 옮겨서 다시 실행하세요." >&2
  exit 1
fi

# main checkout 의 경로 — git worktree list 에서 첫 번째 (= bare/main) 항목.
# 일반적으로 prunable 가 아닌 첫 항목이 main.
IFS= read -r -d '' first_entry < <(git worktree list --porcelain -z)
main_path=${first_entry#worktree }
if [[ -z "$main_path" ]]; then
  echo "✗ 'git worktree list' 결과가 비어있습니다." >&2
  exit 1
fi

if [[ "$main_path" == "$toplevel" ]]; then
  echo "ℹ main checkout 입니다 — symlink 셋업이 필요 없습니다."
  exit 0
fi

main_env="$main_path/backend/.env"
worktree_env="$toplevel/backend/.env"

if [[ ! -f "$main_env" ]]; then
  echo "✗ main 의 backend/.env 가 없습니다: $main_env" >&2
  echo "  먼저 main 에서 'cp backend/.env.example backend/.env' + JWT_SECRET / ENCRYPTION_KEYS 채워주세요." >&2
  exit 1
fi

worktree_data="$toplevel/backend/data"
main_data="$main_path/backend/data"
mkdir -p "$main_data" "$toplevel/backend"

# Keep local artifacts intact if the user needs to reconcile two stores.
if [[ -L "$worktree_data" ]]; then
  if [[ ! "$worktree_data" -ef "$main_data" ]]; then
    echo "기존 backend/data 링크가 main과 다릅니다: $worktree_data" >&2
    exit 1
  fi
elif [[ -e "$worktree_data" ]]; then
  if ! rmdir "$worktree_data"; then
    echo "기존 backend/data를 보존했습니다. 내용을 확인한 뒤 다시 실행하세요." >&2
    exit 1
  fi
fi

if [[ -d "$worktree_env" ]]; then
  echo "backend/.env 경로에 디렉터리가 있습니다: $worktree_env" >&2
  exit 1
fi

if [[ -f "$worktree_env" && ! -L "$worktree_env" ]]; then
  backup=$(mktemp "$worktree_env.bak-XXXXXXXX")
  mv "$worktree_env" "$backup"
  echo "기존 backend/.env 백업: $backup"
fi

relative_target() {
  python3 -c 'import os, sys; print(os.path.relpath(sys.argv[1], sys.argv[2]))' "$1" "$toplevel/backend"
}

if [[ ! -L "$worktree_env" || ! "$worktree_env" -ef "$main_env" ]]; then
  ln -sf "$(relative_target "$main_env")" "$worktree_env"
fi
if [[ ! -L "$worktree_data" ]]; then
  ln -s "$(relative_target "$main_data")" "$worktree_data"
fi
echo "✓ backend/.env → $(readlink "$worktree_env")"
echo "✓ backend/data → $(readlink "$worktree_data")"

echo
echo "다음 가이드:"
echo "  1) backend 실행: cd backend && uv run uvicorn app.main:app --reload --port 8001 --reload-dir app"
echo "     (--reload-dir app — publish/install 시 data/ 변경이 reload 트리거하는 것 방지)"
echo "  2) frontend 실행: cd frontend && pnpm dev"
echo
echo "참고: ADR-018 — storage_path 는 settings.data_root 기준 상대경로로 저장됩니다."
echo "       backend/data symlink + 상대경로 컬럼의 이중 방어로 worktree 정리 후에도"
echo "       main 데이터가 보존됩니다."
