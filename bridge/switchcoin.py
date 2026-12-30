"""Switch the whole rig to another of the pool's coins.

Every coin is SHA-256, so nothing about the miners changes except the stratum
port and the wallet address.  What has to be rewritten:

  ~/.config/arty-miner/env               the FPGAs' bridge
  ~/.config/arty-miner/gpu-ccminer.json  this desktop's GPUs
  <host>:~/ccminer.json                  each Jetson (listed in hosts.json)
  <host>:~/cpuminer.json                 a Jetson's CPU miner: its own entry
                                         with service "cpuminer" (same keys)
  ASIC_MINERS in the env                 each NerdQAxe/Bitaxe, over its HTTP
                                         API (port + address, then a reboot);
                                         worker name = <address>.<name>

hosts.json (mode 600) is a list of
  {"name": "...", "host": "...", "user": "...",
   "remote_cfg": "/home/.../ccminer.json", "service": "ccminer"}

The bridge restarts itself afterwards; optional remote hosts are restarted over
key-authenticated SSH using `sudo -n` restricted to the miner service units.
No passwords are stored in the repository.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import threading
import time

from . import axe
from . import coins as coinsmod

ENV = pathlib.Path(os.path.expanduser("~/.config/arty-miner/env"))
GPU_CFG = pathlib.Path(os.path.expanduser("~/.config/arty-miner/gpu-ccminer.json"))
HOSTS = pathlib.Path(os.path.expanduser("~/.config/arty-miner/hosts.json"))


def _set_env(port: int, user: str) -> None:
    lines = ENV.read_text().splitlines() if ENV.is_file() else []
    keep, seen = [], set()
    for line in lines:
        k = line.split("=", 1)[0].strip()
        if k in ("POOL_PORT", "POOL_USER"):
            seen.add(k)
            continue
        keep.append(line)
    keep += [f"POOL_PORT={port}", f"POOL_USER={user}"]
    ENV.write_text("\n".join(keep) + "\n")


def _set_ccminer(path: pathlib.Path, port: int, user: str) -> None:
    cfg = json.loads(path.read_text()) if path.is_file() else {}
    url = cfg.get("url", "stratum+tcp://blockforgepool.com:3345")
    host = url.split("//", 1)[-1].split(":")[0]
    cfg["url"] = f"stratum+tcp://{host}:{port}"
    cfg["user"] = user
    path.write_text(json.dumps(cfg, indent=2))


def _ssh(host: dict, remote_py: str) -> tuple[bool, str]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
           "-o", "IdentitiesOnly=yes", "-i", os.path.expanduser("~/.ssh/id_ed25519"),
           "-o", "ConnectTimeout=8", f"{host['user']}@{host['host']}", remote_py]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]


def apply(sym: str, address: str, log=print) -> list[str]:
    """Point the rig at `sym`'s wallet address.  Returns a report per device."""
    coin = coinsmod.BY_SYM.get(sym)
    if coin is None:
        raise ValueError(f"unknown coin {sym}")
    report = []
    _set_env(coin["port"], address)
    report.append(f"bridge (FPGAs): port {coin['port']}, address saved")
    if GPU_CFG.is_file():
        _set_ccminer(GPU_CFG, coin["port"], address)
        report.append(f"desktop GPUs: port {coin['port']}")
    if HOSTS.is_file():
        hosts = json.loads(HOSTS.read_text())
        for h in hosts:
            py = (f"python3 - <<'EOF'\n"
                  f"import json;p='{h['remote_cfg']}';d=json.load(open(p));"
                  f"d['url']=d['url'].rsplit(':',1)[0]+':{coin['port']}';"
                  f"d['user']={address!r};json.dump(d,open(p,'w'),indent=2)\nEOF\n"
                  f"sudo -n systemctl restart {h.get('service','ccminer')}")
            ok, out = _ssh(h, py)
            report.append(f"{h['name']}: {'ok' if ok else 'FAILED ' + out}")
            log(f"switch: {h['name']} -> {sym}: {'ok' if ok else out}")
    for name, host in axe.from_env(ENV):
        try:
            axe.repoint(host, coin["port"], f"{address}.{name}")
            report.append(f"{name}: ok")
            log(f"switch: {name} -> {sym}: ok")
        except Exception as exc:                # noqa: BLE001 - report, carry on
            report.append(f"{name}: FAILED {exc}")
            log(f"switch: {name} -> {sym}: {exc}")
    saved = coinsmod.load()
    saved["addresses"][sym] = address
    saved["active"] = sym
    coinsmod.save(saved)

    def restart_local():
        time.sleep(1.5)
        for svc in ("arty-miner",):
            subprocess.run(["systemctl", "--user", "restart", svc],
                           capture_output=True)
    threading.Thread(target=restart_local, daemon=True).start()
    report.append("bridge restarting; the desktop miner picks the new config up")
    return report
