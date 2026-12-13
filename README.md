Tableau de bord web pour serveur Linux : CPU, RAM, disque, reseau. Python, sans dependance.

<img width="1917" height="961" alt="image" src="https://github.com/MrAuronTV/mon-dashboard/blob/main/apercu.png?raw=true" />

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

# Support

Discord : https://discord.gg/dDUXt2J                                                                                                
Website : https://mraurontv.fr
