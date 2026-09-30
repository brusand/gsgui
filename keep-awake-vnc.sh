#!/bin/bash

# Script pour empêcher la mise en veille du Mac quand VNC est actif
# Utilisation: ./keep-awake-vnc.sh start|stop|status

PID_FILE="/tmp/keep-awake-vnc.pid"
LOG_FILE="/tmp/keep-awake-vnc.log"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

is_vnc_active() {
    # Vérifie si une session VNC est active (Screen Sharing)
    if pgrep -x "screensharingd" > /dev/null; then
        return 0
    else
        return 1
    fi
}

start() {
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p "$PID" > /dev/null 2>&1; then
            log "⚠️  Le service est déjà en cours d'exécution (PID: $PID)"
            exit 1
        else
            rm -f "$PID_FILE"
        fi
    fi

    log "🚀 Démarrage du service keep-awake pour VNC..."

    # Lancer caffeinate en arrière-plan
    # -d = empêche l'écran de se mettre en veille
    # -i = empêche le système de se mettre en veille
    caffeinate -di &
    CAFFEINATE_PID=$!

    echo $CAFFEINATE_PID > "$PID_FILE"
    log "✅ Service démarré (PID: $CAFFEINATE_PID)"
    log "📺 L'écran et le système resteront éveillés"
}

stop() {
    if [ ! -f "$PID_FILE" ]; then
        log "⚠️  Le service n'est pas en cours d'exécution"
        exit 1
    fi

    PID=$(cat "$PID_FILE")
    if ps -p "$PID" > /dev/null 2>&1; then
        kill "$PID"
        rm -f "$PID_FILE"
        log "✅ Service arrêté (PID: $PID)"
    else
        rm -f "$PID_FILE"
        log "⚠️  Le processus n'existe plus"
    fi
}

status() {
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p "$PID" > /dev/null 2>&1; then
            log "✅ Service actif (PID: $PID)"
            if is_vnc_active; then
                log "📺 Session VNC détectée"
            else
                log "⚠️  Aucune session VNC détectée"
            fi
        else
            log "❌ Service arrêté (PID obsolète)"
            rm -f "$PID_FILE"
        fi
    else
        log "❌ Service arrêté"
    fi
}

case "$1" in
    start)
        start
        ;;
    stop)
        stop
        ;;
    status)
        status
        ;;
    restart)
        stop 2>/dev/null
        sleep 1
        start
        ;;
    *)
        echo "Usage: $0 {start|stop|status|restart}"
        exit 1
        ;;
esac
