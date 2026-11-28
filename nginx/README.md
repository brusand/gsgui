# Configuration Nginx pour GSGUI

Ce répertoire contient les fichiers de configuration nginx nécessaires pour déployer GSGUI en production avec reverse proxy.

## Architecture

```
Internet → nginx (port 443) → Services locaux
                             ├─ GSGUI Frontend (port 3000)
                             └─ Web Analyzer (port 5001) via /analyzer/
```

## Fichiers

- `brunold.conf.example` - Configuration nginx complète pour brunold.ddns.net
  - Reverse proxy vers GSGUI sur port 3000
  - Reverse proxy vers Web Analyzer sur port 5001 avec préfixe `/analyzer/`
  - Support SSL avec Let's Encrypt
  - Support WebSocket pour Vite HMR

## Installation

### 1. Copier la configuration

```bash
# macOS avec Homebrew
sudo cp nginx/brunold.conf.example /opt/homebrew/etc/nginx/servers/brunold.conf

# Linux
sudo cp nginx/brunold.conf.example /etc/nginx/sites-available/gsgui
sudo ln -s /etc/nginx/sites-available/gsgui /etc/nginx/sites-enabled/
```

### 2. Adapter la configuration

Modifier les chemins et domaines selon votre environnement:
- `server_name` → votre domaine
- Chemins des certificats SSL
- Ports si différents

### 3. Certificats SSL avec Let's Encrypt

```bash
# macOS
brew install certbot

# Générer les certificats
sudo certbot certonly --webroot \
  -w /opt/homebrew/var/www/letsencrypt \
  -d votre-domaine.ddns.net \
  --non-interactive \
  --agree-tos \
  --email votre@email.com

# Copier les certificats dans un emplacement accessible
sudo cp /etc/letsencrypt/live/votre-domaine/fullchain.pem /opt/homebrew/etc/nginx/ssl/letsencrypt-fullchain.pem
sudo cp /etc/letsencrypt/live/votre-domaine/privkey.pem /opt/homebrew/etc/nginx/ssl/letsencrypt-privkey.pem
sudo chmod 644 /opt/homebrew/etc/nginx/ssl/letsencrypt-*.pem
```

### 4. Tester et recharger nginx

```bash
# Tester la configuration
nginx -t

# Recharger nginx
# macOS
brew services restart nginx

# Linux
sudo systemctl reload nginx
```

## Points clés de la configuration

### Web Analyzer avec préfixe `/analyzer/`

Le Web Analyzer est accessible via `/analyzer/` grâce à:

1. **Configuration nginx** - retire le préfixe avant de proxifier:
   ```nginx
   location /analyzer/ {
       proxy_pass http://127.0.0.1:5001/;
   }
   ```

2. **Variable d'environnement** - Flask sait qu'il est sous `/analyzer/`:
   ```bash
   export ANALYZER_BASE_PATH='/analyzer'
   ```

3. **JavaScript dynamique** - tous les appels API utilisent le base path:
   ```javascript
   const API_BASE_PATH = '/analyzer';
   fetch(`${API_BASE_PATH}/api/endpoint`)
   ```

### Support WebSocket pour Vite

Important pour le développement avec hot-reload:
```nginx
proxy_http_version 1.1;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection "upgrade";
```

## Renouvellement des certificats

Les certificats Let's Encrypt expirent tous les 90 jours. Configurer le renouvellement automatique:

```bash
# Ajouter une tâche cron pour renouveler automatiquement
sudo crontab -e

# Ajouter cette ligne (renouvellement chaque lundi à 3h du matin)
0 3 * * 1 certbot renew --quiet && cp /etc/letsencrypt/live/*/fullchain.pem /opt/homebrew/etc/nginx/ssl/letsencrypt-fullchain.pem && cp /etc/letsencrypt/live/*/privkey.pem /opt/homebrew/etc/nginx/ssl/letsencrypt-privkey.pem && brew services restart nginx
```

## Troubleshooting

### Web Analyzer retourne des erreurs 404

Vérifier que:
1. La variable `ANALYZER_BASE_PATH='/analyzer'` est bien exportée au démarrage
2. Le service est bien démarré: `./process-manager-portable.sh status`
3. Les logs nginx: `tail -f /opt/homebrew/var/log/nginx/brunold_ssl_error.log`

### Certificats SSL invalides

```bash
# Vérifier l'expiration
openssl x509 -in /opt/homebrew/etc/nginx/ssl/letsencrypt-fullchain.pem -noout -dates

# Renouveler manuellement
sudo certbot renew --force-renewal
```

### Port 5001 non accessible

Normal! Le Web Analyzer n'est accessible que via nginx sur `/analyzer/`, pas directement sur le port 5001 depuis Internet. C'est volontaire pour des raisons de sécurité.
