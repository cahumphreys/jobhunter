#!/usr/bin/env bash
#
# JobHunter daily run wrapper.
# Called by launchd (macOS) or cron (Linux).
#

set -euo pipefail

# cd to project root (where this script lives)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Activate venv if it exists
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

echo "--- JobHunter run at $(date) ---"
python -m src.main
echo "--- Finished at $(date) ---"
