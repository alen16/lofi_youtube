#!/bin/bash
# Disable the daily lofi pipeline cron entry now that the Claude scheduler runs it.
# Safe to re-run — only comments lines that aren't already commented.

set -euo pipefail

BACKUP="$HOME/crontab.backup.$(date +%Y%m%d-%H%M%S).txt"

# Backup first
crontab -l > "$BACKUP"
echo "Backup saved: $BACKUP"

# Comment out any non-comment line referencing daily_lofi_pipeline.py
crontab -l | awk '
  /daily_lofi_pipeline\.py/ && $0 !~ /^[[:space:]]*#/ {
    print "# DISABLED " strftime("%Y-%m-%d") " — moved to Claude scheduler: " $0
    next
  }
  { print }
' | crontab -

echo
echo "Updated crontab:"
crontab -l | grep -E "(daily_lofi|cleanup_old)" || echo "  (no matching lines)"
