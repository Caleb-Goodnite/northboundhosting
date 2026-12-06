"""End-to-end test: three real agents on localhost, plus membership unit tests.

Run from the project folder:  python3 -m unittest discover -s tests -v
"""

import asyncio
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nbmesh import pki, wire                      # noqa: E402
from nbmesh.membership import Membership           # noqa: E402

GOSSIP = {"interval": 0.2, "fanout": 3, "suspect_after": 1.5, "dead_after": 3.0,
          "reap_after": 3600, "timeout": 2.0}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=30) as r:
        return json.loads(r.read())


def post(port, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def wait_for(pred, timeout=15, step=0.2):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


class ClusterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="nbmesh-test-")
        ca = os.path.join(cls.tmp, "ca")
        pki.init_ca(ca)
        cls.nodes, cls.procs = {}, {}
        ids = ["nb-a", "nb-b", "nb-c"]
        ports = {i: (free_port(), free_port()) for i in ids}
        first = f"127.0.0.1:{ports['nb-a'][0]}"
        for i, region in zip(ids, ["us-east", "us-east", "eu-west"]):
            d = os.path.join(cls.tmp, i)
            pki.issue(ca, d, i, ips=["127.0.0.1"])
            shutil.copy(os.path.join(ca, "ca.crt"), d)
            mesh, apiport = ports[i]
            cfg = {"node_id": i, "listen": f"127.0.0.1:{mesh}", "seeds": [first],
                   "data_dir": os.path.join(d, "data"),
                   "tls": {"ca": "ca.crt", "cert": "node.crt", "key": "node.key"},
                   "local_api": {"listen": f"127.0.0.1:{apiport}"},
                   "meta": {"region": region, "roles": ["game", "backup"]},
                   "gossip": GOSSIP, "stats_interval": 0.5}
            with open(os.path.join(d, "config.json"), "w") as f:
                json.dump(cfg, f)
            cls.nodes[i] = {"dir": d, "api": apiport, "mesh": mesh}
            cls.start(i)
        cls.ca = ca

    @classmethod
    def start(cls, i):
        d = cls.nodes[i]["dir"]
        with open(os.path.join(d, "agent.log"), "a") as log:
            cls.procs[i] = subprocess.Popen(
                [sys.executable, "-m", "nbmesh", "agent", "--config",
                 os.path.join(d, "config.json"), "--log-level", "DEBUG"],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs.values():
            p.terminate()
        for p in cls.procs.values():
            p.wait(10)
        if os.environ.get("KEEP"):
            print("kept", cls.tmp)
        else:
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def statuses(self, i):
        return {m["id"]: m["status"] for m in get(self.nodes[i]["api"], "/v1/members")["members"]}

    def test_1_converges(self):
        ok = wait_for(lambda: all(
            self.statuses(i) == {"nb-a": "alive", "nb-b": "alive", "nb-c": "alive"}
            for i in self.nodes))
        self.assertTrue(ok, {i: self.statuses(i) for i in self.nodes})

    def test_2_rpc_and_broadcast(self):
        a = self.nodes["nb-a"]["api"]
        r = post(a, "/v1/call", {"node": "nb-c", "name": "echo", "args": {"x": 1}})
        self.assertEqual(r, {"from": "nb-a", "args": {"x": 1}})
        allr = post(a, "/v1/call", {"node": "*", "name": "node.info"})
        self.assertEqual(sorted(allr), ["nb-a", "nb-b", "nb-c"])
        self.assertTrue(all(v["ok"] for v in allr.values()))
        b = post(a, "/v1/broadcast", {"topic": "game.started", "data": {"server": "mc-1"}})
        self.assertEqual(set(b.values()), {"delivered"})
        evs = get(self.nodes["nb-b"]["api"], "/v1/events")
        self.assertTrue(any(e["topic"] == "game.started" and e["origin"] == "nb-a" for e in evs))

    def test_3_place(self):
        r = post(self.nodes["nb-b"]["api"], "/v1/place", {"need": {"mem_mb": 256}})
        self.assertIsNotNone(r["best"])
        self.assertEqual(len(r["ranked"]), 3)
        r = post(self.nodes["nb-b"]["api"], "/v1/place", {"region": "eu-west"})
        self.assertEqual(r["best"]["id"], "nb-c")
        r = post(self.nodes["nb-b"]["api"], "/v1/place", {"need": {"mem_mb": 10 ** 9}})
        self.assertIsNone(r["best"])

    def test_4_backups(self):
        a = self.nodes["nb-a"]["api"]
        src = os.path.join(self.tmp, "world.tar")
        data = os.urandom(3_500_000)
        with open(src, "wb") as f:
            f.write(data)
        r = post(a, "/v1/backups/replicate", {"path": src, "copies": 2})
        self.assertEqual(r["stored"], 2, r)
        # other-region node (nb-c) must be chosen first
        self.assertEqual(r["results"][0]["node"], "nb-c")
        ls = get(a, "/v1/backups")
        holders = [n for n, v in ls.items() if any(b["name"] == "world.tar" for b in v["backups"])]
        self.assertEqual(sorted(holders), ["nb-b", "nb-c"])
        dest = os.path.join(self.tmp, "restored.tar")
        post(a, "/v1/backups/restore", {"node": "nb-c", "name": "world.tar", "dest": dest})
        with open(dest, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), hashlib.sha256(data).hexdigest())
        # bad names are refused
        with self.assertRaises(urllib.error.HTTPError) as cm:
            post(a, "/v1/backups/replicate", {"path": src, "name": "../../etc/x"})
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()
        r = post(a, "/v1/backups/delete", {"node": "nb-b", "name": "world.tar"})
        self.assertTrue(r["deleted"])

    def test_5_foreign_certificate_rejected(self):
        other = os.path.join(self.tmp, "evil-ca")
        pki.init_ca(other)
        pki.issue(other, other, "nb-a")  # same name, wrong CA
        ctx = wire.client_context(os.path.join(self.ca, "ca.crt"),
                                  os.path.join(other, "node.crt"), os.path.join(other, "node.key"))
        with self.assertRaises(Exception):
            asyncio.run(wire.call(f"127.0.0.1:{self.nodes['nb-b']['mesh']}", ctx, "ping"))

    def test_6_failure_detection_and_rejoin(self):
        self.procs["nb-c"].kill()
        self.procs["nb-c"].wait()
        self.assertTrue(wait_for(lambda: self.statuses("nb-a").get("nb-c") == "dead", 10))
        self.assertTrue(wait_for(lambda: any(
            e["topic"] == "member.dead" and e["data"]["node"] == "nb-c"
            for e in get(self.nodes["nb-a"]["api"], "/v1/events")), 5))
        self.start("nb-c")
        self.assertTrue(wait_for(lambda: self.statuses("nb-a").get("nb-c") == "alive"
                                 and self.statuses("nb-c").get("nb-b") == "alive", 15))

    def test_7_graceful_leave(self):
        self.procs["nb-b"].terminate()
        self.procs["nb-b"].wait(10)
        self.assertTrue(wait_for(lambda: self.statuses("nb-a").get("nb-b") == "left", 5))
        self.start("nb-b")
        self.assertTrue(wait_for(lambda: self.statuses("nb-a").get("nb-b") == "alive", 15))


class MembershipTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        clock = lambda: self.now  # noqa: E731
        self.a = Membership("a", "h:1", {}, GOSSIP, clock)
        self.b = Membership("b", "h:2", {}, GOSSIP, clock)

    def test_merge_and_status(self):
        self.b.tick()
        self.a.merge(self.b.digest())
        self.assertEqual({m["id"]: m["status"] for m in self.a.snapshot()},
                         {"a": "alive", "b": "alive"})
        self.now += 2
        self.assertEqual(self.a.status(self.a.members["b"]), "suspect")
        self.now += 2
        self.assertEqual(self.a.status(self.a.members["b"]), "dead")

    def test_stale_entry_is_not_alive_to_newcomer(self):
        self.a.merge(self.b.digest())
        self.now += 10                       # b silent for 10s as far as a knows
        c = Membership("c", "h:3", {}, GOSSIP, lambda: self.now)
        c.merge(self.a.digest())
        self.assertEqual(c.status(c.members["b"]), "dead")

    def test_old_version_ignored(self):
        self.b.tick(); self.b.tick()
        self.a.merge(self.b.digest())
        stale = self.b.digest()
        stale["b"]["hb"] = 1
        self.a.merge(stale)
        self.assertEqual(self.a.members["b"].heartbeat, 2)


if __name__ == "__main__":
    unittest.main()
