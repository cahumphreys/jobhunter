#!/usr/bin/env bash
#
# JobHunter weekly report wrapper.
# Called by launchd on Sundays at 9 AM Pacific.
# Runs: discovery (all strategies) + auto-expand + weekly report generation.
#

set -euo pipefail

# cd to project root (where this script lives)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Activate venv if it exists
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

echo "--- JobHunter weekly report at $(date) ---"
python -m src.main --weekly-report
echo "--- Weekly report finished at $(date) ---"
