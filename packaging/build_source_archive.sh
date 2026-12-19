#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
VERSION="$(PYTHONPATH="$ROOT/src" "$PYTHON" -c 'import jitenrt; print(jitenrt.__version__)')"
OUTPUT_DIR="${1:-$ROOT/build}"
mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
OUTPUT="$OUTPUT_DIR/JitenRT-${VERSION}-source.zip"
STAGE_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/jitenrt-source.XXXXXX")"
SOURCE_ROOT="$STAGE_ROOT/jitenrt"

cleanup() {
  if [[ -d "$STAGE_ROOT" ]] && [[ "$(basename "$STAGE_ROOT")" == jitenrt-source.* ]]; then
    rm -rf -- "$STAGE_ROOT"
  fi
}
trap cleanup EXIT

for command in tar zip; do
  if ! command -v "$command" >/dev/null; then
    echo "Required command not found: $command" >&2
    exit 1
  fi
done

mkdir -p "$SOURCE_ROOT"

# Stage the distributable source beneath one stable archive root. Build output,
# repository metadata, virtual environments, and generated caches are excluded.
tar \
  --exclude='./build' \
  --exclude='./dist' \
  --exclude='./.git' \
  --exclude='./.pytest_cache' \
  --exclude='./.mypy_cache' \
  --exclude='./.ruff_cache' \
  --exclude='./.venv' \
  --exclude='./tests/frames' \
  --exclude='*.egg-info' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.pyo' \
  -C "$ROOT" -cf - . | tar -C "$SOURCE_ROOT" -xf -

rm -f -- "$OUTPUT"
(
  cd "$STAGE_ROOT"
  zip -q -r "$OUTPUT" jitenrt
)

echo "$OUTPUT"
