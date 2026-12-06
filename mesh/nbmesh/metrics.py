"""Live resource stats for this machine, read from /proc and the filesystem."""

import os
import shutil
import time


def _meminfo():
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                out[k] = int(v.split()[0])  # kB
    except OSError:
        pass
    return out


def _uptime():
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except OSError:
        return None


def collect(data_dir):
    cpus = os.cpu_count() or 1
    load1, load5, load15 = os.getloadavg()
    mem = _meminfo()
    du = shutil.disk_usage(data_dir)
    return {
        "time": time.time(),
        "cpus": cpus,
        "load1": round(load1, 2),
        "load5": round(load5, 2),
        "load_per_cpu": round(load1 / cpus, 3),
        "mem_total_mb": mem.get("MemTotal", 0) // 1024,
        "mem_avail_mb": mem.get("MemAvailable", 0) // 1024,
        "disk_total_gb": round(du.total / 1e9, 1),
        "disk_free_gb": round(du.free / 1e9, 1),
        "uptime_s": _uptime(),
    }
