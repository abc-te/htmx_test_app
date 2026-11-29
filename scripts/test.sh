#!/usr/bin/env bash
# 使い方: scripts/test.sh [all|backend|frontend] [pytestの引数...]
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
target="${1:-all}"
shift || true

# 手元のソースをマウントするため、変更のたびにイメージを作り直す必要はない。
# 依存パッケージ（pyproject.toml）を変えたときは docker compose build app を実行する。
run_backend() {
  docker compose run --rm --no-deps -T \
    -v "$PWD/app:/app/app:ro" \
    -v "$PWD/tests:/app/tests:ro" \
    -v "$PWD/samples:/app/samples:ro" \
    -v "$PWD/pyproject.toml:/app/pyproject.toml:ro" \
    app python -m pytest -q -p no:cacheprovider "$@"
}

run_frontend() {
  docker run --rm -v "$PWD/frontend:/frontend:ro" -v "$PWD/tests:/tests:ro" \
    -v "$PWD/app/static:/app/static:ro" -w /frontend node:22-alpine sh -c 'node --test src/*.test.js'
}

case "$target" in
  all) run_backend "$@"; run_frontend ;;
  backend) run_backend "$@" ;;
  frontend) run_frontend ;;
  *) echo "使い方: scripts/test.sh [all|backend|frontend] [pytestの引数...]" >&2; exit 2 ;;
esac
