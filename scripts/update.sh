#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
UPSTREAM_MODE="check"

for arg in "$@"; do
  case "$arg" in
    --sync|--sync-upstreams) UPSTREAM_MODE="sync" ;;
    --check-upstreams) UPSTREAM_MODE="check" ;;
    --skip-upstreams) UPSTREAM_MODE="skip" ;;
    -h|--help)
      echo "Usage: super-crawl-update [--sync|--sync-upstreams|--check-upstreams|--skip-upstreams]"
      exit 0
      ;;
    *)
      echo "Unknown flag: $arg" >&2
      exit 1
      ;;
  esac
done

if [ -d "$REPO_DIR/.git" ]; then
  if [ -z "$(git -C "$REPO_DIR" status --porcelain)" ]; then
    if git -C "$REPO_DIR" remote get-url origin >/dev/null 2>&1; then
      echo "Pulling latest super-crawl..."
      git -C "$REPO_DIR" pull --ff-only
    fi
  else
    echo "WARN: $REPO_DIR has local changes; skipping git pull"
  fi
fi

if [ -f "$REPO_DIR/scripts/sync_upstreams.py" ]; then
  if [ "$UPSTREAM_MODE" = "sync" ]; then
    python3 "$REPO_DIR/scripts/sync_upstreams.py" --sync
  elif [ "$UPSTREAM_MODE" = "check" ]; then
    python3 "$REPO_DIR/scripts/sync_upstreams.py" --check || true
  fi
fi

bash "$REPO_DIR/scripts/install.sh"
bash "$REPO_DIR/scripts/doctor.sh"
