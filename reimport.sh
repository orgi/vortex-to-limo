#!/usr/bin/env bash
set -euo pipefail

# reimport.sh — Clean Limo staging dir and re-run the Vortex → Limo migration.
#
# Usage:
#   ./reimport.sh                 # full import
#   ./reimport.sh --dry-run       # clean + dry-run only (no files written)

LIMO_STAGING="${LIMO_STAGING:-$HOME/Games/Limo-Stage}"
LIMO_DB="$LIMO_STAGING/lmm_mods.json"

echo "============================================================"
echo "  Vortex → Limo: Clean & Re-import"
echo "============================================================"

# --- Validate ----------------------------------------------------------
if [[ ! -f "$LIMO_DB" ]]; then
    echo "❌ $LIMO_DB not found. Is LIMO_STAGING correct?"
    exit 1
fi

# --- Step 1: Remove numbered symlinks ----------------------------------
echo ""
echo "🧹 Removing symlinks from $LIMO_STAGING ..."
count=0
for f in "$LIMO_STAGING"/*; do
    [[ -L "$f" ]] || continue
    rm "$f"
    (( count++ )) || true
done
echo "   Removed $count symlink(s)"

# --- Step 2: Reset lmm_mods.json --------------------------------------
echo ""
echo "🧹 Resetting $LIMO_DB ..."
python3 - "$LIMO_DB" << 'PYEOF'
import json, sys

path = sys.argv[1]
with open(path) as f:
    data = json.load(f)

n_mods = len(data.get("installed_mods", []))
data["installed_mods"] = []
data["groups"] = []
data["tools"] = []
data["manual_tags"] = []

for d in data.get("deployers", []):
    for p in d.get("profiles", []):
        p["loadorder"] = []

with open(path, "w") as f:
    json.dump(data, f, indent=2)

print(f"   Cleared {n_mods} mod(s), reset loadorders & groups")
PYEOF

# --- Step 3: Re-run migration -----------------------------------------
echo ""
echo "🚀 Running migration ..."
cd "$(dirname "$0")"
uv run python main.py --auto --debug "$@"
