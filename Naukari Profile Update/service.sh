#!/bin/bash
# ============================================================
#  Naukri Updater — Service Manager
#  Usage: ./service.sh [start|stop|restart|status|logs]
# ============================================================

PLIST_NAME="com.aman.naukriupdater"
PLIST_SRC="/Users/aman/Desktop/Naukari Profile Update/com.aman.naukriupdater.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"
LOG_DIR="/Users/aman/Desktop/Naukari Profile Update/logs"

_ensure_logs() {
    mkdir -p "$LOG_DIR"
}

cmd_start() {
    _ensure_logs
    cp "$PLIST_SRC" "$PLIST_DEST"
    launchctl load -w "$PLIST_DEST"
    echo "✅ Naukri Updater service started (runs in background, survives sleep/lock)."
    echo "   Logs: $LOG_DIR/naukri_updater.log"
}

cmd_stop() {
    launchctl unload -w "$PLIST_DEST" 2>/dev/null && echo "🛑 Naukri Updater service stopped." || echo "ℹ️  Service was not running."
}

cmd_restart() {
    cmd_stop
    sleep 1
    cmd_start
}

cmd_status() {
    if launchctl list | grep -q "$PLIST_NAME"; then
        PID=$(launchctl list | grep "$PLIST_NAME" | awk '{print $1}')
        echo "🟢 Service is RUNNING (PID: $PID)"
    else
        echo "🔴 Service is NOT running."
    fi
}

cmd_logs() {
    echo "─── STDOUT (last 50 lines) ────────────────────────────"
    tail -n 50 "$LOG_DIR/naukri_updater.log" 2>/dev/null || echo "(no log yet)"
    echo ""
    echo "─── STDERR (last 20 lines) ────────────────────────────"
    tail -n 20 "$LOG_DIR/naukri_updater_err.log" 2>/dev/null || echo "(no errors)"
}

case "$1" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    logs)    cmd_logs ;;
    *)
        echo "Usage: $0 {start|stop|restart|status|logs}"
        echo ""
        echo "  start    — Install & start as a background service"
        echo "  stop     — Stop and uninstall the service"
        echo "  restart  — Restart the service"
        echo "  status   — Check if the service is running"
        echo "  logs     — Tail the log output"
        exit 1
        ;;
esac
