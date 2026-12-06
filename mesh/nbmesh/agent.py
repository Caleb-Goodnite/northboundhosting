"""The Northbound Mesh agent: one per dedicated server."""

import asyncio
import contextlib
import hashlib
import importlib
import json
import logging
import os
import random
import shutil
import signal
import sys
import time
from collections import deque

from . import __version__, metrics, placement, wire
from .backups import BackupError, Store, check_name, sha256_file
from .config import split_hostport
from .localapi import LocalAPI
from .membership import ALIVE, DEAD, LEFT, SUSPECT, Membership

log = logging.getLogger("nbmesh")


class Agent:
    def __init__(self, cfg):
        self.cfg = cfg
        self.id = cfg["node_id"]
        g = cfg["gossip"]
        self.timeout = g["timeout"]
        os.makedirs(cfg["data_dir"], exist_ok=True)
        tls = cfg["tls"]
        self.server_ctx = wire.server_context(tls["ca"], tls["cert"], tls["key"])
        self.client_ctx = wire.client_context(tls["ca"], tls["cert"], tls["key"])
        self.members = Membership(self.id, cfg["advertise"], cfg["meta"], g)
        self.store = Store(cfg["data_dir"], cfg["backups"]["max_size_gb"],
                           cfg["backups"]["min_free_gb"])
        self.events = deque(maxlen=2000)
        self.event_seq = 0
        self.event_listeners = []     # plugin callbacks: fn(event) or async fn(event)
        self.stats_providers = []     # plugin callbacks returning a dict merged into stats
        self.handlers = {}            # RPC name -> async fn(args, caller) -> result
        self._last_status = {}
        self._tasks = []
        self._stopping = asyncio.Event()
        self.started = time.time()
        self._register_builtins()
        self._load_plugins()

    # ------------------------------------------------------------------ setup
    def handler(self, name):
        """Decorator for plugins: @agent.handler("game.start")"""
        def deco(fn):
            self.handlers[name] = fn
            return fn
        return deco

    def _register_builtins(self):
        async def info(args, caller):
            return {"id": self.id, "version": __version__, "addr": self.cfg["advertise"],
                    "meta": self.cfg["meta"], "started": self.started,
                    "handlers": sorted(self.handlers)}

        async def stats(args, caller):
            return self._collect_stats()

        async def echo(args, caller):
            return {"from": caller, "args": args}

        self.handlers.update({"node.info": info, "node.stats": stats, "echo": echo})

    def _load_plugins(self):
        for p in self.cfg["plugin_paths"]:
            if p not in sys.path:
                sys.path.insert(0, p)
        for modname in self.cfg["plugins"]:
            mod = importlib.import_module(modname)
            mod.register(self)
            log.info("loaded plugin %s", modname)

    def _collect_stats(self):
        s = metrics.collect(self.cfg["data_dir"])
        for provider in self.stats_providers:
            try:
                s.update(provider() or {})
            except Exception:
                log.exception("stats provider failed")
        return s

    # -------------------------------------------------------------- lifecycle
    async def run(self):
        host, port = split_hostport(self.cfg["listen"])
        self.members.set_stats(await asyncio.to_thread(self._collect_stats))
        server = await asyncio.start_server(self._serve_peer, host, port, ssl=self.server_ctx,
                                            ssl_handshake_timeout=self.timeout)
        api = LocalAPI(self, self.cfg["local_api"])
        await api.start()
        log.info("node %s listening on %s (advertising %s), local API on %s",
                 self.id, self.cfg["listen"], self.cfg["advertise"], self.cfg["local_api"]["listen"])

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._stopping.set)

        self._tasks = [asyncio.create_task(self._gossip_loop()),
                       asyncio.create_task(self._stats_loop())]
        await self._stopping.wait()

        log.info("leaving the cluster")
        self.members.leave()
        await self._gossip_round(fanout=len(self.members.members))
        for t in self._tasks:
            t.cancel()
        server.close()
        await api.stop()

    def stop(self):
        self._stopping.set()

    # ----------------------------------------------------------------- gossip
    async def _gossip_loop(self):
        interval = self.cfg["gossip"]["interval"]
        while True:
            self.members.tick()
            try:
                await self._gossip_round()
            except Exception:
                log.exception("gossip round failed")
            self._watch_status()
            for gone in self.members.reap():
                log.info("forgot %s", gone)
            await asyncio.sleep(interval * random.uniform(0.8, 1.2))

    async def _gossip_round(self, fanout=None):
        fanout = fanout or self.cfg["gossip"]["fanout"]
        targets = [(m.addr, m.id) for m in self.members.peers()]
        random.shuffle(targets)
        targets = targets[:fanout]
        # Occasionally poke dead members (they may be back) and always use the
        # seeds while we know no live peers.
        dead = self.members.peers((DEAD,))
        if dead and random.random() < 0.2:
            d = random.choice(dead)
            targets.append((d.addr, d.id))
        if not self.members.peers((ALIVE,)):
            have = {t[0] for t in targets}
            targets += [(s, None) for s in self.cfg["seeds"]
                        if s != self.cfg["advertise"] and s not in have]
        if targets:
            await asyncio.gather(*(self._exchange(a, i) for a, i in targets))

    async def _exchange(self, addr, expect_id):
        try:
            theirs = await wire.call(addr, self.client_ctx, "gossip", self.members.digest(),
                                     expect_id=expect_id, timeout=self.timeout)
        except Exception as e:
            log.debug("gossip with %s failed: %s", addr, e)
            return
        for mid in self.members.merge(theirs or {}):
            log.info("discovered %s", mid)

    async def _stats_loop(self):
        while True:
            await asyncio.sleep(self.cfg["stats_interval"])
            try:
                self.members.set_stats(await asyncio.to_thread(self._collect_stats))
            except Exception:
                log.exception("collecting stats failed")

    def _watch_status(self):
        if self.members.conflicts:
            log.error("another node is running with node_id %r; give each node its own id",
                      self.id)
            self.members.conflicts.clear()
        now_status = {m["id"]: m["status"] for m in self.members.snapshot() if not m["self"]}
        for mid, st in now_status.items():
            prev = self._last_status.get(mid)
            if st != prev:
                topic = "member.joined" if prev is None else f"member.{st}"
                lvl = logging.WARNING if st in (SUSPECT, DEAD) else logging.INFO
                log.log(lvl, "%s is %s", mid, st)
                self._deliver({"topic": topic, "origin": self.id, "data": {"node": mid}})
        self._last_status = now_status

    # ------------------------------------------------------------ peer server
    async def _serve_peer(self, reader, writer):
        who = wire.peer_identity(writer) or ""
        try:
            if not who.startswith("node:"):
                raise PermissionError("only node certificates may use the mesh port")
            caller = who[5:]
            req = await asyncio.wait_for(wire.read_header(reader), self.timeout)
            method, params = req.get("method"), req.get("params") or {}
            body_len = int(req.get("body_len") or 0)
            result, body = await self._dispatch_peer(caller, method, params, reader, body_len)
            if body:
                path, length = body
                await wire.write_frame(writer, {"ok": True, "result": result, "body_len": length})
                await wire.stream_file_out(writer, path, length)
            else:
                await wire.write_frame(writer, {"ok": True, "result": result})
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except Exception as e:
            if not isinstance(e, (BackupError, PermissionError, KeyError, ValueError)):
                log.exception("peer request from %s failed", who)
            with contextlib.suppress(Exception):
                await wire.write_frame(writer, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _dispatch_peer(self, caller, method, params, reader, body_len):
        if body_len and method != "backup.put":
            raise ValueError("this method takes no body")
        if method == "gossip":
            self.members.merge(params)
            return self.members.digest(), None
        if method == "ping":
            return {"id": self.id, "time": time.time()}, None
        if method == "call":
            return await self._run_handler(params.get("name"), params.get("args"), caller), None
        if method == "event":
            self._deliver({"topic": str(params.get("topic")), "origin": caller,
                           "data": params.get("data")})
            return {"delivered": True}, None
        if method == "backup.put":
            # Store under the *caller's* id: a node can only write its own backups.
            meta = await self.store.receive(caller, params["name"], body_len,
                                            str(params["sha256"]), reader)
            log.info("stored backup %s/%s (%d bytes)", caller, meta["name"], meta["size"])
            return meta, None
        if method == "backup.list":
            return self.store.list(), None
        if method == "backup.get":
            path, meta = self.store.locate(params["origin"], params["name"])
            return meta, (path, meta["size"])
        if method == "backup.delete":
            if params.get("origin") != caller:
                raise PermissionError("a node may only delete its own backups")
            self.store.delete(params["origin"], params["name"])
            return {"deleted": True}, None
        raise KeyError(f"unknown method {method!r}")

    async def _run_handler(self, name, args, caller):
        fn = self.handlers.get(name)
        if fn is None:
            raise KeyError(f"no handler {name!r} on {self.id}")
        return await fn(args, caller)

    # --------------------------------------------------------- cluster actions
    def _member(self, node_id):
        m = self.members.members.get(node_id)
        if m is None:
            raise KeyError(f"unknown node {node_id!r}")
        return m

    async def peer_call(self, node_id, method, params=None, **kw):
        m = self._member(node_id)
        kw.setdefault("timeout", self.timeout)
        return await wire.call(m.addr, self.client_ctx, method, params, expect_id=node_id, **kw)

    async def call(self, node_id, name, args=None, timeout=None):
        """Run RPC handler `name` on a node ("*" = every live node)."""
        if node_id == "*":
            ids = [self.id] + [m.id for m in self.members.peers((ALIVE,))]
            results = await asyncio.gather(*(self._call_one(i, name, args, timeout) for i in ids))
            return dict(zip(ids, results))
        return (await self._call_one(node_id, name, args, timeout, raise_errors=True))["result"]

    async def _call_one(self, node_id, name, args, timeout, raise_errors=False):
        try:
            if node_id == self.id:
                res = await self._run_handler(name, args, self.id)
            else:
                res = await self.peer_call(node_id, "call", {"name": name, "args": args},
                                           timeout=timeout or self.timeout)
            return {"ok": True, "result": res}
        except Exception as e:
            if raise_errors:
                raise
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    async def broadcast(self, topic, data=None):
        """Send an event to every live node, this one included."""
        self._deliver({"topic": topic, "origin": self.id, "data": data})
        peers = self.members.peers((ALIVE,))

        async def one(m):
            try:
                await self.peer_call(m.id, "event", {"topic": topic, "data": data})
                return m.id, "delivered"
            except Exception as e:
                return m.id, f"failed: {e}"

        return {self.id: "delivered", **dict(await asyncio.gather(*(one(m) for m in peers)))}

    def _deliver(self, ev):
        self.event_seq += 1
        ev = {"seq": self.event_seq, "time": time.time(), **ev}
        self.events.append(ev)
        for fn in self.event_listeners:
            try:
                r = fn(ev)
                if asyncio.iscoroutine(r):
                    asyncio.create_task(r)
            except Exception:
                log.exception("event listener failed")
        if self.cfg["event_hook"]:
            asyncio.create_task(self._run_hook(ev))

    async def _run_hook(self, ev):
        try:
            proc = await asyncio.create_subprocess_exec(
                self.cfg["event_hook"], stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(proc.communicate(json.dumps(ev).encode()), 60)
            if proc.returncode:
                log.warning("event hook exited %s: %s", proc.returncode, err.decode()[-500:])
        except Exception as e:
            log.warning("event hook failed: %s", e)

    def place(self, need=None, roles=None, region=None):
        ranked, rejected = placement.rank(self.members.snapshot(), need, roles, region)
        return {"best": ranked[0] if ranked else None, "ranked": ranked, "rejected": rejected}

    # ---------------------------------------------------------------- backups
    def backup_targets(self, copies):
        """Live peers with the backup role; other regions and most free disk first."""
        my_region = self.cfg["meta"].get("region", "")
        cands = [m for m in self.members.peers((ALIVE,))
                 if "backup" in m.meta.get("roles", [])]
        cands.sort(key=lambda m: (m.meta.get("region", "") == my_region and bool(my_region),
                                  -(m.stats.get("disk_free_gb") or 0)))
        return cands[:copies]

    async def replicate(self, path, name=None, copies=1):
        name = check_name(name or os.path.basename(path))
        if not os.path.isfile(path):
            raise BackupError(f"{path} is not a file")
        size = os.path.getsize(path)
        digest = await asyncio.to_thread(sha256_file, path)
        targets = self.backup_targets(int(copies))
        if not targets:
            raise BackupError("no live peer with the 'backup' role to copy to")

        async def one(m):
            try:
                meta = await self.peer_call(m.id, "backup.put", {"name": name, "sha256": digest},
                                            upload=(path, size))
                return {"node": m.id, "ok": True, "meta": meta}
            except Exception as e:
                return {"node": m.id, "ok": False, "error": f"{type(e).__name__}: {e}"}

        results = await asyncio.gather(*(one(m) for m in targets))
        ok = sum(r["ok"] for r in results)
        self._deliver({"topic": "backup.replicated", "origin": self.id,
                       "data": {"name": name, "size": size, "sha256": digest, "copies": ok}})
        return {"name": name, "size": size, "sha256": digest, "requested": int(copies),
                "stored": ok, "results": results}

    async def list_backups(self):
        out = {self.id: {"ok": True, "backups": self.store.list()}}

        async def one(m):
            try:
                return m.id, {"ok": True, "backups": await self.peer_call(m.id, "backup.list")}
            except Exception as e:
                return m.id, {"ok": False, "error": str(e)}

        out.update(dict(await asyncio.gather(*(one(m) for m in self.members.peers((ALIVE,))))))
        return out

    async def restore(self, node_id, name, dest, origin=None):
        """Download backup <origin>/<name> held on node_id to dest, verifying sha256."""
        origin = origin or self.id
        if os.path.exists(dest):
            raise BackupError(f"{dest} already exists")
        if node_id == self.id:
            src, meta = self.store.locate(origin, name)
            await asyncio.to_thread(shutil.copyfile, src, dest)
            return {"dest": dest, **meta}
        tmp = dest + ".part"
        h = hashlib.sha256()

        async def sink(reader, length):
            with open(tmp, "wb") as f:
                left = length
                while left:
                    chunk = await reader.read(min(wire.CHUNK, left))
                    if not chunk:
                        raise BackupError("connection closed mid-download")
                    h.update(chunk)
                    await asyncio.to_thread(f.write, chunk)
                    left -= len(chunk)

        try:
            meta = await self.peer_call(node_id, "backup.get", {"origin": origin, "name": name},
                                        download=sink)
            if h.hexdigest() != meta["sha256"]:
                raise BackupError("checksum mismatch on download")
            os.replace(tmp, dest)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp)
        return {"dest": dest, **meta}

    async def delete_backup(self, node_id, name):
        if node_id == self.id:
            self.store.delete(self.id, name)
            return {"deleted": True}
        return await self.peer_call(node_id, "backup.delete", {"origin": self.id, "name": name})
