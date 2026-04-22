#!/usr/bin/env bash
#
# Set up daily scheduling for JobHunter.
# Detects macOS vs Linux and configures accordingly.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RUN_SCRIPT="$SCRIPT_DIR/run.sh"
LOG_FILE="$SCRIPT_DIR/data/cron.log"

# Ensure log directory exists
mkdir -p "$SCRIPT_DIR/data"

# Ensure run.sh is executable
chmod +x "$RUN_SCRIPT"

# ─────────────────────────────────────────────
# macOS — launchd
# ─────────────────────────────────────────────
setup_macos() {
    PLIST_NAME="com.jobhunter.daily"
    PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"

    cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$PLIST_NAME</string>

    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$RUN_SCRIPT</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$SCRIPT_DIR</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>8</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>$LOG_FILE</string>

    <key>StandardErrorPath</key>
    <string>$LOG_FILE</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>TZ</key>
        <string>America/Los_Angeles</string>
    </dict>
</dict>
</plist>
EOF

    echo "Created daily plist: $PLIST_PATH"

    # Weekly report plist (Sundays at 9:00 AM)
    WEEKLY_PLIST_NAME="com.jobhunter.weekly"
    WEEKLY_PLIST_PATH="$HOME/Library/LaunchAgents/$WEEKLY_PLIST_NAME.plist"

    cat > "$WEEKLY_PLIST_PATH" <<WEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$WEEKLY_PLIST_NAME</string>

    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>-c</string>
        <string>cd $SCRIPT_DIR && source .venv/bin/activate && python -m src.main --weekly-report</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$SCRIPT_DIR</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Weekday</key>
        <integer>0</integer>
        <key>Hour</key>
        <integer>9</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>$LOG_FILE</string>

    <key>StandardErrorPath</key>
    <string>$LOG_FILE</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>TZ</key>
        <string>America/Los_Angeles</string>
    </dict>
</dict>
</plist>
WEOF

    echo "Created weekly plist: $WEEKLY_PLIST_PATH"
    echo ""

    # Load the schedules
    launchctl unload "$PLIST_PATH" 2>/dev/null || true
    launchctl load "$PLIST_PATH"
    launchctl unload "$WEEKLY_PLIST_PATH" 2>/dev/null || true
    launchctl load "$WEEKLY_PLIST_PATH"
    echo "Schedules loaded!"
    echo "  Daily digest: 8:00 AM Pacific (Mon-Sun)"
    echo "  Weekly report: 9:00 AM Pacific (Sundays)"
    echo ""

    echo "========================================="
    echo "  macOS launchd — Quick Reference"
    echo "========================================="
    echo ""
    echo "  Check status:"
    echo "    launchctl list | grep jobhunter"
    echo ""
    echo "  Run manually now:"
    echo "    launchctl start $PLIST_NAME"
    echo ""
    echo "  Run weekly report now:"
    echo "    launchctl start $WEEKLY_PLIST_NAME"
    echo ""
    echo "  Uninstall:"
    echo "    launchctl unload $PLIST_PATH"
    echo "    launchctl unload $WEEKLY_PLIST_PATH"
    echo "    rm $PLIST_PATH $WEEKLY_PLIST_PATH"
    echo ""
    echo "  View logs:"
    echo "    tail -f $LOG_FILE"
    echo "    tail -f $SCRIPT_DIR/data/jobhunter.log"
    echo ""
    echo "  Reinstall after changes:"
    echo "    bash $SCRIPT_DIR/setup_schedule.sh"
    echo "========================================="
}

# ─────────────────────────────────────────────
# Linux — cron
# ─────────────────────────────────────────────
setup_linux() {
    CRON_DAILY="0 8 * * * $RUN_SCRIPT >> $LOG_FILE 2>&1"
    CRON_WEEKLY="0 9 * * 0 cd $SCRIPT_DIR && source .venv/bin/activate && python -m src.main --weekly-report >> $LOG_FILE 2>&1"
    MARKER_DAILY="# jobhunter-daily"
    MARKER_WEEKLY="# jobhunter-weekly"

    # Remove existing entries, then add both
    (crontab -l 2>/dev/null | grep -v "$MARKER_DAILY" | grep -v "$MARKER_WEEKLY") | {
        cat
        echo "$CRON_DAILY $MARKER_DAILY"
        echo "$CRON_WEEKLY $MARKER_WEEKLY"
    } | crontab -

    echo "Crontab entries installed!"
    echo "  Daily digest: 8:00 AM (Mon-Sun)"
    echo "  Weekly report: 9:00 AM (Sundays)"
    echo ""

    echo "========================================="
    echo "  Linux cron — Quick Reference"
    echo "========================================="
    echo ""
    echo "  Check status:"
    echo "    crontab -l | grep jobhunter"
    echo ""
    echo "  Run manually now:"
    echo "    bash $RUN_SCRIPT"
    echo ""
    echo "  Uninstall:"
    echo "    crontab -l | grep -v jobhunter-daily | crontab -"
    echo ""
    echo "  View logs:"
    echo "    tail -f $LOG_FILE"
    echo "    tail -f $SCRIPT_DIR/data/jobhunter.log"
    echo ""
    echo "  Edit schedule:"
    echo "    crontab -e"
    echo "========================================="
}

# ─────────────────────────────────────────────
# Detect OS and run
# ─────────────────────────────────────────────
echo "Setting up JobHunter daily schedule..."
echo ""

case "$(uname -s)" in
    Darwin)
        echo "Detected: macOS (using launchd)"
        echo ""
        setup_macos
        ;;
    Linux)
        echo "Detected: Linux (using cron)"
        echo ""
        setup_linux
        ;;
    *)
        echo "Unsupported OS: $(uname -s)"
        echo "Manually add this to your scheduler:"
        echo "  Run daily at 8 AM: $RUN_SCRIPT >> $LOG_FILE 2>&1"
        exit 1
        ;;
esac
