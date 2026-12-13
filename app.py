#!/usr/bin/env python3
"""Tableau de bord personnel — 100 % maison, zéro dépendance externe.

Lit les fichiers /proc et /sys du serveur (montés en lecture seule) et sert
une page web avec les mesures en temps réel.
"""
import base64
import glob
import json
import os
import re
import shutil
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

ROOT = os.environ.get("HOSTROOT", "/").rstrip("/") or "/"
if not os.path.isdir(ROOT):
    ROOT = "/"
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8080"))
HERE = os.path.dirname(os.path.abspath(__file__))
DASH_USER = os.environ.get("DASH_USER", "").strip()
DASH_PASS = os.environ.get("DASH_PASS", "").strip()
INTERVAL = float(os.environ.get("SAMPLE_INTERVAL", "1.5"))
VERSION = "4"


def _pick(kind):
    """Trouve le dossier /proc ou /sys du serveur, avec solution de secours."""
    forced = os.environ.get("PROCFS" if kind == "proc" else "SYSFS", "").rstrip("/")
    if forced and os.path.isdir(forced):
        return forced
    for base in (ROOT, "/host"):
        cand = os.path.join(base, kind)
        if os.path.isdir(cand):
            return cand
    return "/" + kind


PROC = _pick("proc")
SYS = _pick("sys")


def hp(*parts):
    """Chemin vers un fichier du serveur hôte (proc, sys ou racine)."""
    rel = os.path.join(*parts) if parts else ""
    if rel.startswith("proc/"):
        return os.path.join(PROC, rel[5:])
    if rel.startswith("sys/"):
        return os.path.join(SYS, rel[4:])
    return os.path.join(ROOT, rel)


def read_text(path, default=None):
    try:
        with open(path, "r", errors="ignore") as f:
            return f.read()
    except OSError:
        return default


# ---------------------------------------------------------------- CPU
def cpu_times():
    """(global, [par coeur]) — compteurs de temps CPU en jiffies."""
    agg, cores = None, []
    for line in (read_text(hp("proc/stat"), "") or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "cpu":
            agg = [int(x) for x in parts[1:]]
        elif parts[0].startswith("cpu") and parts[0][3:].isdigit():
            cores.append([int(x) for x in parts[1:]])
        else:
            break
    return agg, cores


def cpu_delta(prev, cur):
    """Retourne (usage %, user %, system %) entre deux relevés."""
    if not prev or not cur:
        return 0.0, 0.0, 0.0
    n = min(len(prev), len(cur))
    d = [cur[i] - prev[i] for i in range(n)]
    total = sum(d)
    if total <= 0:
        return 0.0, 0.0, 0.0
    idle = d[3] + (d[4] if n > 4 else 0)
    user = d[0] + (d[1] if n > 1 else 0)
    system = d[2]
    return ((1 - idle / total) * 100.0, user * 100.0 / total, system * 100.0 / total)


# -------------------------------------------------------------- mémoire
def meminfo():
    raw = {}
    for line in (read_text(hp("proc/meminfo"), "") or "").splitlines():
        key, _, rest = line.partition(":")
        val = rest.split()
        if val:
            try:
                raw[key] = int(val[0]) * 1024
            except ValueError:
                pass
    total = raw.get("MemTotal", 0)
    avail = raw.get("MemAvailable", raw.get("MemFree", 0))
    cache = raw.get("Cached", 0) + raw.get("Buffers", 0) + raw.get("SReclaimable", 0)
    swap_total = raw.get("SwapTotal", 0)
    return {
        "total": total,
        "used": max(0, total - avail),
        "available": avail,
        "cache": cache,
        "swap_total": swap_total,
        "swap_used": max(0, swap_total - raw.get("SwapFree", 0)),
    }


# --------------------------------------------------------------- disque
DEV_RE = re.compile(r"^(sd[a-z]+|nvme\d+n\d+|vd[a-z]+|xvd[a-z]+|mmcblk\d+|dm-\d+)$")


def disk_io():
    """(octets lus, octets écrits) cumulés."""
    rd = wr = 0
    for line in (read_text(hp("proc/diskstats"), "") or "").splitlines():
        f = line.split()
        if len(f) < 10 or not DEV_RE.match(f[2]):
            continue
        try:
            rd += int(f[5]) * 512
            wr += int(f[9]) * 512
        except ValueError:
            pass
    return rd, wr


def disk_usage():
    try:
        u = shutil.disk_usage(hp())
        return {"total": u.total, "used": u.used, "free": u.free}
    except OSError:
        return {"total": 0, "used": 0, "free": 0}


# ---------------------------------------------------------------- réseau
# Interfaces créées par le système ou par Docker : on les ignore.
VIRTUAL_IFACE = re.compile(
    r"^(lo|docker\d*|br-[0-9a-f]+|veth[0-9a-z]+|virbr\d*|vnet\d+|tun\d*|tap\d*|"
    r"wg\d*|tailscale\d*|cni\d*|flannel\.[0-9a-z]+|kube-.*|dummy\d*|ifb\d*)$"
)


def net_io():
    """(octets reçus, octets envoyés, interface la plus active).

    Lit /proc/net/dev, ignore les interfaces virtuelles (Docker, VPN, boucle locale)
    et retient celle qui a le plus de trafic. Le nom vient du serveur :
    eth0, enp4s0, ens18… selon la machine.
    """
    rx = tx = 0
    iface = "-"
    best = -1
    lines = (read_text(hp("proc/net/dev"), "") or "").splitlines()[2:]
    for line in lines:
        name, _, rest = line.partition(":")
        name = name.strip()
        f = rest.split()
        if not name or VIRTUAL_IFACE.match(name) or len(f) < 16:
            continue
        try:
            irx, itx = int(f[0]), int(f[8])
        except ValueError:
            continue
        rx += irx
        tx += itx
        if irx + itx > best:
            best = irx + itx
            iface = name
    return rx, tx, iface


# ------------------------------------------------------------- capteurs
def cpu_temp():
    paths = sorted(glob.glob(hp("sys/class/thermal/thermal_zone*/temp")))
    paths += sorted(glob.glob(hp("sys/class/hwmon/hwmon*/temp1_input")))
    for path in paths:
        val = read_text(path)
        if not val:
            continue
        try:
            t = int(val.strip()) / 1000.0
        except ValueError:
            continue
        if -20 < t < 150:
            return round(t, 1)
    return None


def tcp_count():
    n = 0
    for path in ("proc/net/tcp", "proc/net/tcp6"):
        for line in (read_text(hp(path), "") or "").splitlines()[1:]:
            f = line.split()
            if len(f) > 3 and f[3] == "01":
                n += 1
    return n


def proc_snapshot():
    """pid -> (ticks CPU, nom, mémoire résidente)."""
    out = {}
    base = PROC
    try:
        entries = os.listdir(base)
    except OSError:
        return out
    for pid in entries:
        if not pid.isdigit():
            continue
        stat = read_text(os.path.join(base, pid, "stat"))
        if not stat:
            continue
        close = stat.rfind(")")
        open_ = stat.find("(")
        if close < 0 or open_ < 0:
            continue
        name = stat[open_ + 1:close]
        fields = stat[close + 2:].split()
        try:
            ticks = int(fields[11]) + int(fields[12])
        except (IndexError, ValueError):
            continue
        rss = 0
        statm = (read_text(os.path.join(base, pid, "statm"), "") or "").split()
        if len(statm) > 1:
            try:
                rss = int(statm[1]) * 4096
            except ValueError:
                pass
        out[pid] = (ticks, name, rss)
    return out


# ------------------------------------------------------------- collecteur
class Sampler(threading.Thread):
    """Relève les mesures en boucle et garde un historique court."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.data = {}
        self.hist = {k: deque(maxlen=60) for k in ("cpu", "rx", "tx", "disk")}
        self.prev_cpu, self.prev_cores = cpu_times()
        self.prev_io = disk_io()
        self.prev_rx, self.prev_tx, _ = net_io()
        self.prev_procs = proc_snapshot()
        self.last_proc_time = time.time()
        self.prev_time = time.time()
        self.tick = 0
        self.inline = False
        self.hostname = (read_text(hp("proc/sys/kernel/hostname"), "") or "serveur").strip()
        self.os_name = "Linux"
        for line in (read_text(hp("etc/os-release"), "") or "").splitlines():
            if line.startswith("PRETTY_NAME="):
                self.os_name = line.split("=", 1)[1].strip().strip('"')
                break

    def sample(self):
        now = time.time()
        dt = max(0.25, now - self.prev_time)

        agg, cores = cpu_times()
        total, user, system = cpu_delta(self.prev_cpu, agg)
        core_pcts = []
        for prev, cur in zip(self.prev_cores, cores):
            core_pcts.append(round(cpu_delta(prev, cur)[0], 1))

        rd, wr = disk_io()
        rx, tx, iface = net_io()

        dr = max(0, rd - self.prev_io[0]) / dt
        dw = max(0, wr - self.prev_io[1]) / dt
        nrx = max(0, rx - self.prev_rx) / dt * 8.0
        ntx = max(0, tx - self.prev_tx) / dt * 8.0

        top = []
        if self.tick % 3 == 0:
            procs = proc_snapshot()
            elapsed = max(1.0, now - self.last_proc_time)
            span = 100.0 / (elapsed * max(1, len(core_pcts) or 1))
            self.last_proc_time = now
            for pid, (ticks, name, rss) in procs.items():
                old = self.prev_procs.get(pid)
                delta = max(0, ticks - old[0]) if old else 0
                top.append({
                    "pid": int(pid) if pid.isdigit() else 0,
                    "name": name,
                    "cpu": round(delta * span, 1),
                    "mem": rss,
                })
            top.sort(key=lambda p: (p["cpu"], p["mem"]), reverse=True)
            for p in top:
                p["cpu"] = min(p["cpu"], 100.0 * max(1, len(core_pcts)))
            top = top[:6]
            self.prev_procs = procs
        else:
            with self.lock:
                top = self.data.get("procs", [])

        load = (read_text(hp("proc/loadavg"), "0 0 0") or "0 0 0").split()[:3]
        uptime = 0.0
        up = read_text(hp("proc/uptime"), "")
        if up:
            try:
                uptime = float(up.split()[0])
            except (IndexError, ValueError):
                pass

        mem = meminfo()
        disk = disk_usage()

        with self.lock:
            self.hist["cpu"].append(round(total, 1))
            self.hist["rx"].append(round(nrx))
            self.hist["tx"].append(round(ntx))
            self.hist["disk"].append(round(dr + dw))
            self.data = {
                "ts": now,
                "host": self.hostname,
                "os": self.os_name,
                "cpu": {
                    "total": round(total, 1),
                    "user": round(user, 1),
                    "system": round(system, 1),
                    "cores": core_pcts,
                    "load": load,
                    "temp": cpu_temp(),
                },
                "mem": mem,
                "disk": {**disk, "read": round(dr), "write": round(dw)},
                "net": {"rx": round(nrx), "tx": round(ntx), "iface": iface},
                "sys": {
                    "uptime": int(uptime),
                    "procs": len(self.prev_procs),
                    "tcp": tcp_count(),
                },
                "procs": top,
            }

        self.prev_cpu, self.prev_cores = agg, cores
        self.prev_io = (rd, wr)
        self.prev_rx, self.prev_tx = rx, tx
        self.prev_time = now
        self.tick += 1

    def payload(self):
        # Si le fil de mesure n'a pas pu demarrer (limite de threads du serveur),
        # on releve les mesures directement dans la requete.
        if not self.is_alive() and time.time() - self.prev_time >= INTERVAL:
            try:
                self.sample()
            except Exception:
                pass
        with self.lock:
            out = dict(self.data)
            out["history"] = {k: list(v) for k, v in self.hist.items()}
            return out

    def run(self):
        while True:
            try:
                self.sample()
            except Exception:
                pass
            time.sleep(INTERVAL)


# ---------------------------------------------------------------- serveur
SAMPLER = Sampler()


def load_index():
    path = os.path.join(HERE, "index.html")
    with open(path, "r", encoding="utf-8") as f:
        return f.read().encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "MonDashboard/1.0"

    def log_message(self, fmt, *args):
        pass

    def authorized(self):
        if not DASH_USER or not DASH_PASS:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(header[6:]).decode("utf-8", "replace")
        except Exception:
            return False
        return raw == f"{DASH_USER}:{DASH_PASS}"

    def stream(self):
        """Envoie un flux sans fin (jusqu'à ce que le client coupe)."""
        limit = 0
        if "mb=" in self.path:
            try:
                limit = int(self.path.split("mb=", 1)[1].split("&")[0]) * 1024 * 1024
            except ValueError:
                limit = 0
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        block = bytes(range(256)) * 1024          # 256 Kio par écriture
        sent = 0
        self.wfile.flush()
        try:
            while True:
                if limit and sent >= limit:
                    break
                chunk = block if not limit else block[:min(len(block), limit - sent)]
                self.wfile.write(chunk)
                sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_GET(self):
        if not self.authorized():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Dashboard"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        path = self.path.split("?")[0]
        if path == "/api/stream":
            self.stream()
            return
        if path == "/api/stats":
            body = json.dumps(SAMPLER.payload()).encode("utf-8")
            ctype = "application/json"
        elif path in ("/", "/index.html"):
            body = load_index()
            ctype = "text/html; charset=utf-8"
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    threaded = True
    try:
        SAMPLER.start()
    except RuntimeError as exc:
        threaded = False
        SAMPLER.inline = True
        print(f"Attention : fil de mesure impossible ({exc}).", flush=True)
        print("Mesure faite a chaque requete, serveur en mode simple.", flush=True)
    time.sleep(1.5)
    snap = SAMPLER.payload()
    net = snap.get("net", {})
    print(f"Version : {VERSION}", flush=True)
    print(f"Racine serveur : {ROOT}", flush=True)
    print(f"Dossier proc   : {PROC}", flush=True)
    print(f"Dossier sys    : {SYS}", flush=True)
    print(f"Interface reseau detectee : {net.get('iface')}", flush=True)
    print(f"Tableau de bord pret sur le port {LISTEN_PORT}", flush=True)
    server_cls = ThreadingHTTPServer if threaded else HTTPServer
    server = server_cls(("0.0.0.0", LISTEN_PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
