#!/bin/bash

# Script wrapper pour launchd
# Attend que le volume SSD soit monté avant de lancer le process manager

SCRIPT_PATH="/Users/bruno/gsgui/process-manager-portable.sh"
MAX_WAIT=60  # Attendre max 60 secondes

# Attendre que le chemin existe
count=0
while [[ ! -f "$SCRIPT_PATH" && $count -lt $MAX_WAIT ]]; do
    sleep 1
    ((count++))
done

# Si le script existe maintenant, le lancer
if [[ -f "$SCRIPT_PATH" ]]; then
    exec /bin/bash "$SCRIPT_PATH" monitor
else
    echo "Erreur: Script non trouvé après ${MAX_WAIT}s d'attente: $SCRIPT_PATH" >&2
    exit 1
fi
