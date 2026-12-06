"""Cluster membership by heartbeat gossip.

Each node bumps its own heartbeat counter every round and pushes its whole
member table to a few random peers, which reply with theirs (push-pull).
A member is "alive" while its heartbeat keeps advancing; it becomes
"suspect", then "dead", after configured silences. A restarted node gets a
higher incarnation, so its fresh state always wins over stale entries.

Entries carry an "age" (seconds since the sender last saw that member's
heartbeat advance), so a node that has just joined does not mistake a
long-dead member for a live one.
"""

import time
from dataclasses import dataclass, field

ALIVE, SUSPECT, DEAD, LEFT = "alive", "suspect", "dead", "left"


@dataclass
class Member:
    id: str
    addr: str
    incarnation: int
    heartbeat: int = 0
    meta: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    left: bool = False
    last_change: float = 0.0   # local monotonic time the heartbeat last advanced

    def version(self):
        return (self.incarnation, self.heartbeat)

    def to_wire(self, now):
        return {"addr": self.addr, "inc": self.incarnation, "hb": self.heartbeat,
                "meta": self.meta, "stats": self.stats, "left": self.left,
                "age": round(max(0.0, now - self.last_change), 2)}


class Membership:
    def __init__(self, self_id, addr, meta, gossip_cfg, clock=time.monotonic):
        self.clock = clock
        self.cfg = gossip_cfg
        self.self_id = self_id
        now = clock()
        self.me = Member(self_id, addr, time.time_ns(), 0, dict(meta), {}, False, now)
        self.members = {self_id: self.me}
        self.tombstones = {}       # reaped id -> version, so stale gossip cannot revive it
        self.conflicts = set()     # node ids seen with a newer incarnation than ours

    # -- local state -------------------------------------------------------
    def tick(self):
        self.me.heartbeat += 1
        self.me.last_change = self.clock()

    def set_stats(self, stats):
        self.me.stats = stats

    def leave(self):
        self.me.left = True
        self.tick()

    # -- status ------------------------------------------------------------
    def status(self, m, now=None):
        if m.id == self.self_id:
            return LEFT if m.left else ALIVE
        silent = (now if now is not None else self.clock()) - m.last_change
        if m.left:
            return LEFT
        if silent < self.cfg["suspect_after"]:
            return ALIVE
        if silent < self.cfg["dead_after"]:
            return SUSPECT
        return DEAD

    def peers(self, statuses=(ALIVE, SUSPECT)):
        now = self.clock()
        return [m for m in self.members.values()
                if m.id != self.self_id and self.status(m, now) in statuses]

    def snapshot(self):
        now = self.clock()
        out = []
        for m in sorted(self.members.values(), key=lambda m: m.id):
            out.append({"id": m.id, "addr": m.addr, "status": self.status(m, now),
                        "self": m.id == self.self_id, "incarnation": m.incarnation,
                        "heartbeat": m.heartbeat, "last_seen_s": round(now - m.last_change, 1),
                        "meta": m.meta, "stats": m.stats})
        return out

    # -- gossip ------------------------------------------------------------
    def digest(self):
        now = self.clock()
        return {m.id: m.to_wire(now) for m in self.members.values()}

    def merge(self, digest):
        """Fold a peer's table into ours. Returns ids that were new to us."""
        now = self.clock()
        added = []
        for mid, e in digest.items():
            try:
                version = (int(e["inc"]), int(e["hb"]))
                age = max(0.0, float(e.get("age", 0)))
            except (KeyError, TypeError, ValueError):
                continue
            if mid == self.self_id:
                if version[0] > self.me.incarnation:
                    self.conflicts.add(mid)   # another process is using our node id
                continue
            tomb = self.tombstones.get(mid)
            if tomb is not None:
                if version <= tomb:
                    continue
                del self.tombstones[mid]
            m = self.members.get(mid)
            if m is None:
                self.members[mid] = Member(mid, str(e["addr"]), version[0], version[1],
                                           dict(e.get("meta") or {}), dict(e.get("stats") or {}),
                                           bool(e.get("left")), now - age)
                added.append(mid)
            elif version > m.version():
                m.addr, (m.incarnation, m.heartbeat) = str(e["addr"]), version
                m.meta, m.stats = dict(e.get("meta") or {}), dict(e.get("stats") or {})
                m.left = bool(e.get("left"))
                m.last_change = max(m.last_change, now - age)
        return added

    def reap(self):
        """Forget members dead (or left) for longer than reap_after."""
        now = self.clock()
        limit = self.cfg["dead_after"] + self.cfg["reap_after"]
        gone = []
        for mid, m in list(self.members.items()):
            if mid != self.self_id and now - m.last_change > limit:
                self.tombstones[mid] = m.version()
                del self.members[mid]
                gone.append(mid)
        return gone
