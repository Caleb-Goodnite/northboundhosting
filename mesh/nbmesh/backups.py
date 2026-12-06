"""Backup storage on this node: one folder per (origin node, backup name).

Layout: <data_dir>/backups/<origin>/<name>/blob and meta.json.
Uploads are written to a temp file, hashed while they stream in, checked
against the sender's size and sha256, then renamed into place.
"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import time

from .wire import CHUNK

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")


class BackupError(Exception):
    pass


def check_name(name, what="name"):
    if not isinstance(name, str) or not NAME_RE.match(name) or ".." in name:
        raise BackupError(f"invalid backup {what} {name!r}")
    return name


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    def __init__(self, data_dir, max_size_gb, min_free_gb):
        self.root = os.path.join(data_dir, "backups")
        self.max_size = int(max_size_gb * 1e9)
        self.min_free = int(min_free_gb * 1e9)
        os.makedirs(self.root, exist_ok=True)

    def _dir(self, origin, name):
        return os.path.join(self.root, check_name(origin, "origin"), check_name(name))

    async def receive(self, origin, name, size, sha256, reader):
        size = int(size)
        if size < 0 or size > self.max_size:
            raise BackupError(f"backup size {size} exceeds the limit")
        if shutil.disk_usage(self.root).free - size < self.min_free:
            raise BackupError("not enough free disk space on this node")
        final = self._dir(origin, name)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        tmp = final + f".part-{os.getpid()}-{time.time_ns()}"
        os.makedirs(tmp)
        h = hashlib.sha256()
        try:
            with open(os.path.join(tmp, "blob"), "wb") as f:
                left = size
                while left:
                    chunk = await reader.read(min(CHUNK, left))
                    if not chunk:
                        raise BackupError("connection closed mid-upload")
                    h.update(chunk)
                    await asyncio.to_thread(f.write, chunk)
                    left -= len(chunk)
                await asyncio.to_thread(os.fsync, f.fileno())
            if h.hexdigest() != sha256:
                raise BackupError("checksum mismatch; upload discarded")
            meta = {"origin": origin, "name": name, "size": size, "sha256": sha256,
                    "stored_at": time.time()}
            with open(os.path.join(tmp, "meta.json"), "w") as f:
                json.dump(meta, f)
            if os.path.exists(final):
                shutil.rmtree(final)
            os.rename(tmp, final)
            return meta
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def list(self):
        out = []
        if not os.path.isdir(self.root):
            return out
        for origin in sorted(os.listdir(self.root)):
            odir = os.path.join(self.root, origin)
            for name in sorted(os.listdir(odir)) if os.path.isdir(odir) else ():
                if ".part-" in name:
                    continue
                try:
                    with open(os.path.join(odir, name, "meta.json")) as f:
                        out.append(json.load(f))
                except (OSError, ValueError):
                    continue
        return out

    def locate(self, origin, name):
        d = self._dir(origin, name)
        try:
            with open(os.path.join(d, "meta.json")) as f:
                meta = json.load(f)
        except OSError:
            raise BackupError(f"no backup {origin}/{name} on this node")
        return os.path.join(d, "blob"), meta

    def delete(self, origin, name):
        d = self._dir(origin, name)
        if not os.path.isdir(d):
            raise BackupError(f"no backup {origin}/{name} on this node")
        shutil.rmtree(d)
