#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if command -v python3 >/dev/null 2>&1; then
  REAL_HOME="$(python3 -c 'import pwd,os; print(pwd.getpwuid(os.getuid()).pw_dir)')"
else
  REAL_HOME="$HOME"
fi

ERRORS=0

echo "Checking super-crawl skill symlinks:"
for link in \
  "$REAL_HOME/.agents/skills/super-crawl" \
  "$REAL_HOME/.gemini/config/skills/super-crawl" \
  "$REAL_HOME/.claude/skills/super-crawl"; do
  if [ -L "$link" ] && [ -f "$link/SKILL.md" ]; then
    echo "  OK  $link -> $(readlink "$link" 2>/dev/null || echo directory)"
  else
    echo "  MISS $link"
    ERRORS=$((ERRORS + 1))
  fi
done
if [ -d "$REAL_HOME/.codex" ]; then
  link="$REAL_HOME/.codex/skills/super-crawl"
  if [ -L "$link" ] && [ -f "$link/SKILL.md" ]; then
    echo "  OK  $link -> $(readlink "$link" 2>/dev/null || echo directory)"
  else
    echo "  MISS $link"
    ERRORS=$((ERRORS + 1))
  fi
fi

SKILL_MD="$REPO_DIR/skills/super-crawl/SKILL.md"
if [ -s "$SKILL_MD" ]; then
  SIZE=$(wc -c < "$SKILL_MD" | tr -d ' ')
  if [ "$SIZE" -le 8192 ]; then
    echo "  OK  SKILL.md size=$SIZE bytes <= 8192"
  else
    echo "  ERR SKILL.md too large: $SIZE bytes > 8192"
    ERRORS=$((ERRORS + 1))
  fi
else
  echo "  MISS $SKILL_MD"
  ERRORS=$((ERRORS + 1))
fi

echo "Checking super-crawl binaries:"
for bin in super-crawl super-crawl-mcp super-crawl-doctor super-crawl-update super-crawl-upstreams super-crawl-recommend; do
  if [ -x "$REAL_HOME/.local/bin/$bin" ]; then
    echo "  OK  $REAL_HOME/.local/bin/$bin"
  else
    echo "  MISS $REAL_HOME/.local/bin/$bin"
    ERRORS=$((ERRORS + 1))
  fi
done

if [ -f "$REPO_DIR/scripts/sync_upstreams.py" ]; then
  python3 "$REPO_DIR/scripts/sync_upstreams.py" --validate || ERRORS=$((ERRORS + 1))
fi

if [ -f "$REPO_DIR/scripts/recommend.mjs" ] && command -v node >/dev/null 2>&1; then
  node "$REPO_DIR/scripts/recommend.mjs" --self-test || ERRORS=$((ERRORS + 1))
fi

"$REAL_HOME/.local/bin/super-crawl" doctor || ERRORS=$((ERRORS + 1))
[ "$ERRORS" -eq 0 ] || exit 1
