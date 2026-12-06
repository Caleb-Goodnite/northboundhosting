"""Choose which node should run a new game server."""


def rank(members, need=None, roles=None, region=None):
    """members: Membership.snapshot() entries. Returns (ranked, rejected)."""
    need = need or {}
    want_mem = float(need.get("mem_mb", 0))
    want_disk = float(need.get("disk_gb", 0))
    want_cpu = float(need.get("cpus", 0))
    ranked, rejected = [], []
    for m in members:
        why = None
        s, meta = m.get("stats") or {}, m.get("meta") or {}
        if m["status"] != "alive":
            why = f"status {m['status']}"
        elif roles and not set(roles) <= set(meta.get("roles", [])):
            why = "missing role"
        elif region and meta.get("region") != region:
            why = "other region"
        elif not s:
            why = "no stats yet"
        elif s["mem_avail_mb"] < want_mem:
            why = f"only {s['mem_avail_mb']} MB memory free"
        elif s["disk_free_gb"] < want_disk:
            why = f"only {s['disk_free_gb']} GB disk free"
        elif want_cpu and s["cpus"] - s["load1"] < want_cpu:
            why = "not enough idle CPU"
        if why:
            rejected.append({"id": m["id"], "reason": why})
            continue
        cpu_free = max(0.0, 1.0 - s["load_per_cpu"])
        mem_free = s["mem_avail_mb"] / max(1, s["mem_total_mb"])
        disk_free = s["disk_free_gb"] / max(1, s["disk_total_gb"])
        score = round(0.45 * cpu_free + 0.35 * mem_free + 0.20 * disk_free, 4)
        ranked.append({"id": m["id"], "addr": m["addr"], "score": score,
                       "region": meta.get("region", ""), "stats": s})
    ranked.sort(key=lambda r: r["score"], reverse=True)
    return ranked, rejected
