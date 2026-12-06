"""Command line: python3 -m nbmesh <command> ...

Cluster setup (run on an admin machine that holds the CA):
  pki init-ca  --dir ./ca
  pki issue    --dir ./ca --id nb-01 --ip 203.0.113.10 --out ./nb-01

On a node:
  agent --config /etc/nbmesh/config.json
  status | members | events
  call NODE NAME ['{"json":"args"}']     (NODE may be * for every node)
  broadcast TOPIC ['{"json":"data"}']
  place [--mem MB] [--disk GB] [--cpus N] [--role R] [--region R]
  backup push FILE [--name N] [--copies K]
  backup ls
  backup restore NODE NAME DEST [--origin NODE]
  backup rm NODE NAME
"""

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request


def api(args, method, path, body=None):
    url = args.api.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    token = os.environ.get("NBMESH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:
            msg = e.reason
        sys.exit(f"error: {msg}")
    except urllib.error.URLError as e:
        sys.exit(f"error: cannot reach the agent at {args.api} ({e.reason}). Is it running?")


def show(obj):
    print(json.dumps(obj, indent=2))


def jsonarg(s):
    try:
        return json.loads(s) if s else None
    except ValueError:
        sys.exit(f"error: not valid JSON: {s}")


def cmd_status(args):
    data = api(args, "GET", "/v1/members")
    rows = data["members"]
    print(f"{'NODE':<18} {'STATUS':<8} {'ADDRESS':<24} {'REGION':<10} "
          f"{'LOAD/CPU':>8} {'MEM FREE':>10} {'DISK FREE':>10}")
    for m in rows:
        s = m.get("stats") or {}
        name = m["id"] + (" *" if m["self"] else "")
        mem = f"{s['mem_avail_mb'] / 1024:.1f}G" if s else "-"
        disk = f"{s['disk_free_gb']:.0f}G" if s else "-"
        load = f"{s['load_per_cpu']:.2f}" if s else "-"
        print(f"{name:<18} {m['status']:<8} {m['addr']:<24} {m['meta'].get('region', ''):<10} "
              f"{load:>8} {mem:>10} {disk:>10}")
    alive = sum(m["status"] == "alive" for m in rows)
    print(f"\n{alive}/{len(rows)} nodes alive  (* = this node)")


def cmd_events(args):
    after = 0
    while True:
        for e in api(args, "GET", f"/v1/events?after={after}&limit=500"):
            after = e["seq"]
            t = time.strftime("%H:%M:%S", time.localtime(e["time"]))
            print(f"{t} {e['topic']:<22} from {e['origin']:<12} {json.dumps(e.get('data'))}")
        if not args.follow:
            return
        time.sleep(1)


def main(argv=None):
    p = argparse.ArgumentParser(prog="nbmesh", description="Northbound Mesh node agent and CLI")
    p.add_argument("--api", default=os.environ.get("NBMESH_API", "http://127.0.0.1:7947"),
                   help="local API of the agent (env NBMESH_API)")
    p.add_argument("--timeout", type=float, default=600)
    sub = p.add_subparsers(dest="cmd", required=True)

    pki = sub.add_parser("pki", help="cluster certificate authority").add_subparsers(
        dest="pki_cmd", required=True)
    x = pki.add_parser("init-ca", help="create the cluster CA")
    x.add_argument("--dir", required=True)
    x = pki.add_parser("issue", help="issue a node certificate")
    x.add_argument("--dir", required=True, help="CA directory")
    x.add_argument("--id", required=True, help="node id, e.g. nb-01")
    x.add_argument("--out", required=True, help="where to write node.crt/node.key")
    x.add_argument("--ip", action="append", default=[])
    x.add_argument("--dns", action="append", default=[])

    x = sub.add_parser("agent", help="run the node agent")
    x.add_argument("--config", default="/etc/nbmesh/config.json")
    x.add_argument("--log-level", default=os.environ.get("NBMESH_LOG", "INFO"))

    sub.add_parser("status", help="table of nodes")
    sub.add_parser("members", help="full member list as JSON")
    x = sub.add_parser("events", help="recent cluster events")
    x.add_argument("-f", "--follow", action="store_true")
    x = sub.add_parser("call", help="run an RPC handler on a node")
    x.add_argument("node")
    x.add_argument("name")
    x.add_argument("args", nargs="?")
    x = sub.add_parser("broadcast", help="send an event to every node")
    x.add_argument("topic")
    x.add_argument("data", nargs="?")
    x = sub.add_parser("place", help="pick the best node for a new server")
    x.add_argument("--mem", type=float, default=0, help="MB of memory needed")
    x.add_argument("--disk", type=float, default=0, help="GB of disk needed")
    x.add_argument("--cpus", type=float, default=0, help="idle CPUs needed")
    x.add_argument("--role", action="append", default=None)
    x.add_argument("--region")

    b = sub.add_parser("backup", help="replicated backups").add_subparsers(dest="b_cmd",
                                                                          required=True)
    x = b.add_parser("push", help="copy a file to other nodes")
    x.add_argument("file")
    x.add_argument("--name")
    x.add_argument("--copies", type=int, default=1)
    b.add_parser("ls", help="list backups on every node")
    x = b.add_parser("restore", help="fetch a backup from a node")
    x.add_argument("node")
    x.add_argument("name")
    x.add_argument("dest")
    x.add_argument("--origin", help="node that made the backup (default: this node)")
    x = b.add_parser("rm", help="delete one of this node's backups from a node")
    x.add_argument("node")
    x.add_argument("name")

    args = p.parse_args(argv)

    if args.cmd == "pki":
        from . import pki as pkimod
        if args.pki_cmd == "init-ca":
            key, crt = pkimod.init_ca(args.dir)
            print(f"CA created: {crt}\nKeep {key} private; it can mint node certificates.")
        else:
            key, crt = pkimod.issue(args.dir, args.out, args.id, args.ip, args.dns)
            print(f"issued {crt} and {key} for node {args.id}")
        return
    if args.cmd == "agent":
        import asyncio
        from . import config
        from .agent import Agent
        logging.basicConfig(level=args.log_level.upper(),
                            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
        asyncio.run(Agent(config.load(args.config)).run())
        return
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "members":
        return show(api(args, "GET", "/v1/members"))
    if args.cmd == "events":
        return cmd_events(args)
    if args.cmd == "call":
        return show(api(args, "POST", "/v1/call",
                        {"node": args.node, "name": args.name, "args": jsonarg(args.args)}))
    if args.cmd == "broadcast":
        return show(api(args, "POST", "/v1/broadcast",
                        {"topic": args.topic, "data": jsonarg(args.data)}))
    if args.cmd == "place":
        return show(api(args, "POST", "/v1/place",
                        {"need": {"mem_mb": args.mem, "disk_gb": args.disk, "cpus": args.cpus},
                         "roles": args.role, "region": args.region}))
    if args.b_cmd == "push":
        return show(api(args, "POST", "/v1/backups/replicate",
                        {"path": os.path.abspath(args.file), "name": args.name,
                         "copies": args.copies}))
    if args.b_cmd == "ls":
        return show(api(args, "GET", "/v1/backups"))
    if args.b_cmd == "restore":
        return show(api(args, "POST", "/v1/backups/restore",
                        {"node": args.node, "name": args.name, "dest": os.path.abspath(args.dest),
                         "origin": args.origin}))
    if args.b_cmd == "rm":
        return show(api(args, "POST", "/v1/backups/delete", {"node": args.node, "name": args.name}))


if __name__ == "__main__":
    main()
