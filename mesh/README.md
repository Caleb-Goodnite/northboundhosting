# Northbound Mesh

The layer that links every Northbound Hosting server. Each dedicated server
runs one small agent (`nbmesh`). The agents:

- **find each other**: a new server joins by pointing at any existing one (a "seed").
- **know who is up**: heartbeat gossip marks each node `alive`, `suspect`
  (silent 5s), `dead` (silent 15s) or `left` (shut down cleanly).
- **share live load**: CPU load, free memory and free disk of every node.
- **place game servers**: `place` ranks nodes by free capacity and filters by
  memory/disk needed, role and region.
- **run commands on other nodes**: named RPC handlers your hosting software adds as plugins.
- **broadcast events**: e.g. `game.started`, plus automatic `member.dead` alerts.
- **replicate backups**: streams a file to other nodes (a different region
  first), checks it with SHA-256, and restores it on request.

All node-to-node traffic uses mutual TLS 1.3 with certificates from your own
cluster CA. A server without a certificate from that CA cannot connect, and a
node cannot impersonate another node's id.

It needs only Python 3.10+ and `openssl`. There is nothing to `pip install`.

## Ports

| Port | Who reaches it | What it is |
|------|----------------|------------|
| 7946/tcp | the other nodes only | mesh (mutual TLS) |
| 7947/tcp | localhost only | JSON API for the CLI and your panel |

Firewall 7946 so only your own servers can reach it, e.g.
`ufw allow from <other-node-ip> to any port 7946 proto tcp`.

## Setting up a cluster

### 1. Create the cluster CA (once, on an admin machine)

```bash
python3 -m nbmesh pki init-ca --dir ./ca
```

Keep `ca/ca.key` safe and **off the game servers**. Anyone with it can add nodes.

### 2. Issue one certificate per server

```bash
python3 -m nbmesh pki issue --dir ./ca --id nb-01 --ip 203.0.113.10 --out ./nb-01
python3 -m nbmesh pki issue --dir ./ca --id nb-02 --ip 203.0.113.11 --out ./nb-02
```

### 3. Install on each server

Copy this folder to the server, then:

```bash
sudo sh deploy/install.sh
```

Put these four files in `/etc/nbmesh/`: `ca.crt` (from `ca/`), `node.crt` and
`node.key` (from that node's folder), and `config.json` (start from
`deploy/config.example.json`: set `node_id`, `advertise` to the server's own
reachable IP, and `seeds` to another server's address). Then:

```bash
sudo chown root:nbmesh /etc/nbmesh/* && sudo chmod 640 /etc/nbmesh/*
```

```bash
sudo systemctl enable --now nbmesh
```

### 4. Check it

```bash
nbmesh status
```

```
NODE               STATUS   ADDRESS                  REGION     LOAD/CPU   MEM FREE  DISK FREE
nb-01 *            alive    203.0.113.10:7946        us-east        0.04      61.2G       812G
nb-02              alive    203.0.113.11:7946        us-east        0.11      58.9G       790G
```

To add a third server later, repeat steps 2 and 3 for it. Its seed can be any existing node.

## Everyday commands

```bash
nbmesh status                                  # who is up, and their load
nbmesh events -f                               # follow cluster events live
nbmesh place --mem 4096 --disk 20 --role game  # best node for a 4 GB / 20 GB server
nbmesh call nb-02 node.stats                   # run a handler on one node
nbmesh call '*' node.info                      # ...or on all of them
nbmesh broadcast game.started '{"server":"mc-112"}'
nbmesh backup push /srv/games/mc-112.tar.zst --copies 1
nbmesh backup ls
nbmesh backup restore nb-02 mc-112.tar.zst /srv/restore/mc-112.tar.zst
nbmesh backup rm nb-02 mc-112.tar.zst
```

Backups are stored on the receiving node under
`/var/lib/nbmesh/backups/<origin-node>/<name>/`. A node can only write and
delete its own backups on other nodes. Using a new name per backup (for
example with a date) keeps older copies, because pushing the same name again replaces it.

## Connecting your hosting panel

Your panel or provisioning code talks to the agent on its own server over
`http://127.0.0.1:7947` with JSON. If you set `local_api.token` in the
config, send `Authorization: Bearer <token>` with each request.

| Method | Path | Body |
|--------|------|------|
| GET  | `/v1/health` | |
| GET  | `/v1/members` | |
| GET  | `/v1/events?after=<seq>&limit=<n>` | |
| POST | `/v1/call` | `{"node": "nb-02" or "*", "name": "...", "args": {...}}` |
| POST | `/v1/broadcast` | `{"topic": "...", "data": {...}}` |
| POST | `/v1/place` | `{"need": {"mem_mb": 4096, "disk_gb": 20, "cpus": 2}, "roles": ["game"], "region": "us-east"}` |
| GET  | `/v1/backups` | |
| POST | `/v1/backups/replicate` | `{"path": "/abs/file", "name": "optional", "copies": 1}` |
| POST | `/v1/backups/restore` | `{"node": "nb-02", "name": "...", "dest": "/abs/path"}` |
| POST | `/v1/backups/delete` | `{"node": "nb-02", "name": "..."}` |

### Adding your own commands (plugins)

To let one node start a game server on another, write a plugin that the
agent loads on every node:

```python
# /opt/nbmesh-plugins/games.py
import asyncio

def register(agent):
    @agent.handler("game.start")
    async def start(args, caller):
        # args comes from the caller, e.g. {"server": "mc-112"}
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "start", f"game@{args['server']}.service")
        await proc.wait()
        await agent.broadcast("game.started", {"server": args["server"], "node": agent.id})
        return {"started": proc.returncode == 0}

    # extra numbers shown in every node's stats
    agent.stats_providers.append(lambda: {"game_servers": 0})
```

Then add this to `config.json`:

```json
"plugin_paths": ["/opt/nbmesh-plugins"],
"plugins": ["games"]
```

Now `nbmesh call nb-02 game.start '{"server":"mc-112"}'` works from any node.
Check the `args` you receive before acting on them, because any node in the
cluster can call any handler.

### Reacting to events

Set `"event_hook": "/usr/local/bin/on-nbmesh-event"` to run a program for
every event, with the event as JSON on stdin. Use it, for example, to send
a Discord or Slack alert when `member.dead` fires.

## Configuration reference

See `nbmesh/config.py` for every option and its default. The timing settings
are under `gossip`: `interval` (1s), `suspect_after` (5s), `dead_after` (15s).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

This starts three real agents on localhost and covers joining, RPC,
broadcast, placement, backup replication and restore, rejection of a foreign
certificate, crash detection and rejoin, and graceful leave.

## Limits of this version

- Nodes trust each other: any node with a valid certificate can call any
  handler on any other node. Keep the CA key off the nodes so a compromised
  server cannot mint more nodes.
- Placement uses stats that are up to ~5s old. Two placements in the same
  instant may land on the same node. Have one place (your panel) make
  placement decisions.
- There is no certificate revocation yet. To remove a node for good, re-issue
  the CA, or block the node's IP at the firewall.
