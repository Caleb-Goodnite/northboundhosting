"""Agent configuration: a JSON file merged over defaults."""

import copy
import json
import os

DEFAULTS = {
    "node_id": None,                 # unique, e.g. "nb-ash-01"
    "listen": "0.0.0.0:7946",        # mesh port (mutual TLS)
    "advertise": None,               # address other nodes dial, e.g. "203.0.113.10:7946"
    "seeds": [],                     # addresses of a few other nodes to join through
    "data_dir": "/var/lib/nbmesh",
    "tls": {
        "ca": "/etc/nbmesh/ca.crt",
        "cert": "/etc/nbmesh/node.crt",
        "key": "/etc/nbmesh/node.key",
    },
    "local_api": {
        "listen": "127.0.0.1:7947",  # JSON API for the CLI and your panel; keep it on localhost
        "token": None,               # if set, requests need "Authorization: Bearer <token>"
    },
    "meta": {
        "region": "",                # e.g. "us-east"; backups prefer another region
        "roles": ["game", "backup"], # what this node may be used for
    },
    "gossip": {
        "interval": 1.0,             # seconds between gossip rounds
        "fanout": 3,                 # peers contacted per round
        "suspect_after": 5.0,        # seconds without a heartbeat before "suspect"
        "dead_after": 15.0,          # seconds without a heartbeat before "dead"
        "reap_after": 3600.0,        # seconds a dead node stays listed
        "timeout": 3.0,              # per-call network timeout
    },
    "stats_interval": 5.0,
    "backups": {
        "max_size_gb": 500,          # largest single backup accepted
        "min_free_gb": 10,           # refuse a backup that would leave less free space
    },
    "event_hook": None,              # executable run with each event as JSON on stdin
    "plugins": [],                   # python modules exposing register(agent)
    "plugin_paths": [],              # extra import paths for plugins
}


def _merge(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    cfg = _merge(copy.deepcopy(DEFAULTS), raw)
    base = os.path.dirname(os.path.abspath(path))

    def rel(p):
        return p if p is None or os.path.isabs(p) else os.path.join(base, p)

    for k in ("ca", "cert", "key"):
        cfg["tls"][k] = rel(cfg["tls"][k])
    cfg["data_dir"] = rel(cfg["data_dir"])
    if cfg["event_hook"]:
        cfg["event_hook"] = rel(cfg["event_hook"])
    cfg["plugin_paths"] = [rel(p) for p in cfg["plugin_paths"]]

    if not cfg["node_id"]:
        raise ValueError("config: node_id is required")
    if not cfg["advertise"]:
        host, port = split_hostport(cfg["listen"])
        if host in ("0.0.0.0", "::", ""):
            raise ValueError("config: set 'advertise' when listening on all interfaces")
        cfg["advertise"] = cfg["listen"]
    return cfg


def split_hostport(addr):
    host, _, port = addr.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"bad address {addr!r}, expected host:port")
    return host.strip("[]"), int(port)
