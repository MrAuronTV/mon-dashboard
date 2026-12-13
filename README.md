# Tableau de bord serveur

Tableau de bord web pour serveur Linux : CPU, RAM, disque, reseau. Python, sans dependance.

<img width="1917" height="961" alt="Apercu du tableau de bord" src="https://github.com/MrAuronTV/mon-dashboard/blob/main/apercu.png?raw=true" />

Une seule page, un seul fichier Python. Aucune bibliotheque a installer. Le programme lit directement `/proc` et `/sys` du serveur.

Fait maison : pas de Netdata, pas de Beszel, pas d'agent externe.

# Usage

```
services:
  dashboard:
    image: mraurontv/mon-dashboard:tag
    container_name: mon-dashboard
    restart: unless-stopped
    ports:
      - "8081:8081"
    pid: host
    environment:
      - HOSTROOT=/host/root
      - LISTEN_PORT=8081
      - PYTHONUNBUFFERED=1
      #- DASH_USER=admin
      #- DASH_PASS=ton-mot-de-passe
    volumes:
      - /:/host/root:ro
    pids_limit: -1
    ulimits:
      nproc: 65535

```

## Tags de l'image

La liste complete : https://hub.docker.com/r/mraurontv/mon-dashboard/tags

| Tag | Plateforme | Pour quel materiel |
|---|---|---|
| `latest-amd64` | `linux/amd64`, `linux/arm64` | PC, mini-PC, Mac ARM |
| `latest-armv7` | `linux/arm/v7` | Raspberry Pi 32 bits |

# Support

Discord : https://discord.gg/dDUXt2J                                                                                                
Website : https://mraurontv.fr
