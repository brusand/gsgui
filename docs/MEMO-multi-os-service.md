# Mémoire : Support Multi-OS pour le Service de Démarrage Automatique

**Date:** 2026-08-30
**Auteur:** Claude Code
**Statut:** Proposition - À implémenter ultérieurement
**Priorité:** Moyenne

## Contexte

Actuellement, le service de démarrage automatique de GSGUI est configuré uniquement pour macOS avec launchd. Le script `process-manager-portable.sh` est déjà multi-plateforme (macOS, Linux, Windows), mais l'installation du service au démarrage du système n'est pas automatisée ni adaptée à chaque OS.

## État Actuel (macOS uniquement)

### Fichiers impliqués
- `com.gsgui.manager.plist` - Configuration launchd (macOS)
- `launchd-wrapper-wait-mount.sh` - Wrapper pour launchd
- `process-manager-portable.sh` - Script de gestion des processus (déjà multi-OS)

### Processus d'installation actuel
1. Copie manuelle du plist vers `~/Library/LaunchAgents/`
2. Chargement manuel avec `launchctl bootstrap`
3. Configuration spécifique macOS dans le plist

### Limitations
- Installation manuelle requise
- Nécessite la connaissance de launchd (macOS)
- Pas de support pour Linux (systemd)
- Pas de support pour Windows (Task Scheduler)

## Proposition d'Architecture Future

### Structure des Répertoires Proposée

```
gsgui/
├── service-configs/
│   ├── macos/
│   │   ├── com.gsgui.manager.plist
│   │   └── launchd-wrapper.sh
│   ├── linux/
│   │   ├── gsgui-manager.service
│   │   └── systemd-wrapper.sh
│   └── windows/
│       ├── gsgui-task.xml
│       └── task-wrapper.bat
├── install-service.sh           # Script d'installation universel
├── uninstall-service.sh         # Script de désinstallation universel
└── process-manager-portable.sh  # Déjà multi-OS (inchangé)
```

### Script d'Installation Universel

Le script `install-service.sh` détectera automatiquement l'OS et appliquera la configuration appropriée :

```bash
#!/bin/bash
# install-service.sh - Installation universelle du service GSGUI

detect_os() {
    if [[ "$OSTYPE" == "darwin"* ]]; then
        echo "macos"
    elif [[ "$OSTYPE" == "linux-gnu"* ]]; then
        echo "linux"
    elif [[ "$OSTYPE" == "msys" || "$OSTYPE" == "cygwin" || "$OSTYPE" == "win32" ]]; then
        echo "windows"
    else
        echo "unknown"
    fi
}

install_macos() {
    # Installation via launchd
    # - Copier le plist vers ~/Library/LaunchAgents/
    # - Remplacer les chemins dynamiquement
    # - Charger avec launchctl bootstrap
}

install_linux() {
    # Installation via systemd
    # - Copier le service vers /etc/systemd/system/ ou ~/.config/systemd/user/
    # - Remplacer les chemins dynamiquement
    # - Activer avec systemctl enable --user
}

install_windows() {
    # Installation via Task Scheduler
    # - Importer le XML de tâche
    # - Configurer les chemins
    # - Activer la tâche
}
```

## Spécifications Détaillées par OS

### macOS (launchd)

**Fichier:** `service-configs/macos/com.gsgui.manager.plist`

**Caractéristiques:**
- RunAtLoad: true (démarre au boot)
- KeepAlive: false (ne redémarre pas si le script tourne en boucle)
- WorkingDirectory: Chemin dynamique détecté
- Logs: `~/Library/Logs/gsgui/`

**Commandes d'installation:**
```bash
cp service-configs/macos/com.gsgui.manager.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.gsgui.manager.plist
```

### Linux (systemd)

**Fichier:** `service-configs/linux/gsgui-manager.service`

**Exemple de contenu:**
```ini
[Unit]
Description=GSGUI Manager - Backend, Frontend, Collector and Web Analyzer
After=network.target

[Service]
Type=simple
User=%u
WorkingDirectory=/home/%u/gsgui
ExecStart=/home/%u/gsgui/process-manager-portable.sh monitor
Restart=on-failure
RestartSec=10
StandardOutput=append:/home/%u/.local/share/gsgui/logs/service.log
StandardError=append:/home/%u/.local/share/gsgui/logs/service.error.log
Environment="PATH=/home/%u/gsgui/venv/bin:/usr/local/bin:/usr/bin:/bin"

[Install]
WantedBy=default.target
```

**Commandes d'installation:**
```bash
mkdir -p ~/.config/systemd/user/
cp service-configs/linux/gsgui-manager.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable gsgui-manager.service
systemctl --user start gsgui-manager.service
```

### Windows (Task Scheduler)

**Fichier:** `service-configs/windows/gsgui-task.xml`

**Caractéristiques:**
- Démarrage automatique à la connexion
- Exécution en arrière-plan
- Redémarrage automatique en cas d'échec
- Logs vers `%USERPROFILE%\AppData\Local\gsgui\logs\`

**Commandes d'installation:**
```cmd
schtasks /Create /TN "GSGUI Manager" /XML service-configs\windows\gsgui-task.xml
```

## Fonctionnalités du Script d'Installation

### Détection Automatique
1. Détecte l'OS (macOS, Linux, Windows)
2. Détecte le chemin d'installation de GSGUI
3. Détecte l'environnement virtuel Python
4. Détecte les permissions utilisateur

### Remplacement Dynamique des Chemins
Les fichiers de configuration contiennent des placeholders :
- `{{GSGUI_HOME}}` → Chemin absolu vers gsgui/
- `{{VENV_PATH}}` → Chemin vers l'environnement virtuel
- `{{USER_HOME}}` → Répertoire home de l'utilisateur
- `{{USERNAME}}` → Nom d'utilisateur

### Validation
- Vérifie que `process-manager-portable.sh` existe
- Vérifie que le venv existe
- Vérifie les permissions nécessaires
- Teste le démarrage des services avant activation

### Messages Clairs
```
🔍 Détection du système...
   ✅ OS détecté: macOS (darwin)
   ✅ GSGUI installé dans: /Users/bruno/gsgui
   ✅ Environnement virtuel: /Users/bruno/gsgui/venv

📋 Configuration du service...
   ✅ Fichier de configuration préparé
   ✅ Chemins configurés

🚀 Installation du service...
   ✅ Service copié vers ~/Library/LaunchAgents/
   ✅ Service chargé avec launchctl
   ✅ Service démarré avec succès

✅ Installation terminée !

Le service GSGUI démarrera automatiquement au prochain boot.

Commandes utiles:
  - Vérifier le statut: ./process-manager-portable.sh status
  - Voir les logs: tail -f ~/Library/Logs/gsgui/launchd.out.log
  - Désinstaller: ./uninstall-service.sh
```

## Script de Désinstallation

Le script `uninstall-service.sh` devra également détecter l'OS et :
1. Arrêter le service en cours
2. Désactiver le service
3. Supprimer les fichiers de configuration
4. (Optionnel) Supprimer les logs

## Avantages de cette Approche

### Pour les Utilisateurs
- Installation en une seule commande : `./install-service.sh`
- Fonctionne sur macOS, Linux et Windows
- Détection automatique, pas de configuration manuelle
- Messages clairs sur ce qui se passe

### Pour la Maintenance
- Séparation claire des configs par OS
- Un seul script à maintenir (`process-manager-portable.sh`)
- Facilité de test sur différentes plateformes
- Documentation intégrée

### Pour le Développement
- Facile à tester localement
- Pas de dépendances externes
- Compatible avec CI/CD
- Logs standardisés par plateforme

## Ordre de Priorité d'Implémentation

### Phase 1 (Actuel - Terminé)
- ✅ macOS avec launchd
- ✅ Correction des chemins
- ✅ Fix du bug `set -e` dans process-manager-portable.sh

### Phase 2 (Court terme)
- [ ] Déplacer les fichiers macOS vers `service-configs/macos/`
- [ ] Créer `install-service.sh` avec détection OS
- [ ] Créer `uninstall-service.sh`
- [ ] Tester l'installation/désinstallation sur macOS

### Phase 3 (Moyen terme)
- [ ] Implémenter le support Linux (systemd)
- [ ] Créer les fichiers dans `service-configs/linux/`
- [ ] Tester sur Ubuntu/Debian
- [ ] Tester sur Fedora/RHEL

### Phase 4 (Long terme - Optionnel)
- [ ] Implémenter le support Windows (Task Scheduler)
- [ ] Créer les fichiers dans `service-configs/windows/`
- [ ] Tester sur Windows 10/11
- [ ] Documentation Windows spécifique

## Considérations de Sécurité

### Permissions
- Services utilisateur (user-level) par défaut
- Option pour installation système (system-level) avec sudo/admin
- Validation des permissions avant installation

### Chemins
- Utiliser des chemins absolus dans les configs
- Éviter les chemins avec espaces sans quotes
- Valider l'existence des chemins avant configuration

### Logs
- Rotation automatique des logs (à implémenter)
- Limitation de la taille des logs
- Permissions restrictives sur les fichiers de log

## Tests à Effectuer

### Tests d'Installation
- [ ] Installation sur macOS avec utilisateur standard
- [ ] Installation sur macOS avec administrateur
- [ ] Installation sur Linux avec utilisateur standard
- [ ] Installation sur Linux avec sudo
- [ ] Installation sur Windows avec utilisateur standard
- [ ] Installation sur Windows avec administrateur

### Tests de Fonctionnement
- [ ] Démarrage automatique au boot
- [ ] Redémarrage automatique après crash
- [ ] Arrêt propre lors du shutdown
- [ ] Logs correctement écrits
- [ ] Permissions correctes des fichiers créés

### Tests de Désinstallation
- [ ] Désinstallation complète
- [ ] Pas de processus orphelins
- [ ] Fichiers de config supprimés
- [ ] (Optionnel) Logs conservés ou supprimés

## Documentation Utilisateur Requise

### README d'Installation
- Prérequis par OS
- Commande d'installation
- Vérification post-installation
- Commandes de gestion du service

### Troubleshooting
- Le service ne démarre pas
- Les processus crashent
- Problèmes de permissions
- Ports déjà utilisés

### FAQ
- Comment changer le port du backend ?
- Comment désactiver un service (ex: web analyzer) ?
- Comment voir les logs ?
- Comment mettre à jour le service ?

## Références

### Documentation OS
- macOS launchd: https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html
- Linux systemd: https://www.freedesktop.org/software/systemd/man/systemd.service.html
- Windows Task Scheduler: https://docs.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-start-page

### Exemples Similaires
- Projets open-source avec installation multi-OS
- Scripts d'installation de services populaires

## Notes de Migration

### Migration de l'Installation Actuelle
Pour les utilisateurs ayant déjà installé manuellement le service macOS :
1. Désinstaller l'ancien service : `launchctl bootout gui/$(id -u)/com.gsgui.manager`
2. Supprimer l'ancien plist : `rm ~/Library/LaunchAgents/com.gsgui.manager.plist`
3. Utiliser le nouveau script : `./install-service.sh`

### Rétrocompatibilité
- L'ancien `process-manager-portable.sh` reste compatible
- Les anciens logs sont conservés
- Les fichiers PID existants sont réutilisés

## Conclusion

Cette évolution vers un système d'installation multi-OS améliorera significativement l'expérience utilisateur et facilitera le déploiement de GSGUI sur différentes plateformes. L'implémentation sera progressive, en commençant par la refactorisation du support macOS existant avant d'ajouter Linux puis Windows.

**Prochaine étape recommandée:** Phase 2 - Refactorisation de l'installation macOS avec le script universel.
