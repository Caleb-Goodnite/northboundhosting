"""Small JSON-over-HTTP API on localhost, for the CLI and your hosting panel.

Routes (all JSON):
  GET  /v1/health
  GET  /v1/members
  GET  /v1/events?after=<seq>&limit=<n>
  POST /v1/call               {"node": "<id>|*", "name": "...", "args": {...}, "timeout": 10}
  POST /v1/broadcast          {"topic": "...", "data": {...}}
  POST /v1/place              {"need": {"mem_mb":..,"disk_gb":..,"cpus":..}, "roles": [...], "region": ".."}
  GET  /v1/backups
  POST /v1/backups/replicate  {"path": "/abs/file", "name": "optional", "copies": 1}
  POST /v1/backups/restore    {"node": "<id>", "name": "...", "dest": "/abs/path", "origin": "optional"}
  POST /v1/backups/delete     {"node": "<id>", "name": "..."}
"""

import asyncio
import contextlib
import hmac
import json
import logging
from urllib.parse import parse_qs

from .backups import BackupError
from .config import split_hostport

log = logging.getLogger("nbmesh.api")
MAX_BODY = 1 << 20
REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
           405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error",
           502: "Bad Gateway"}


class HTTPError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status


class LocalAPI:
    def __init__(self, agent, cfg):
        self.agent = agent
        self.listen = cfg["listen"]
        self.token = cfg.get("token")
        self.server = None

    async def start(self):
        host, port = split_hostport(self.listen)
        self.server = await asyncio.start_server(self._serve, host, port)

    async def stop(self):
        if self.server:
            self.server.close()

    async def _serve(self, reader, writer):
        status, payload = 200, None
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            parts = line.decode("latin-1").split()
            if len(parts) != 3:
                raise HTTPError(400, "bad request line")
            method, target = parts[0], parts[1]
            headers = {}
            while True:
                h = await asyncio.wait_for(reader.readline(), 10)
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
            n = int(headers.get("content-length") or 0)
            if n > MAX_BODY:
                raise HTTPError(413, "body too large")
            raw = await reader.readexactly(n) if n else b""
            if self.token:
                given = headers.get("authorization", "")
                if not hmac.compare_digest(given.encode(), f"Bearer {self.token}".encode()):
                    raise HTTPError(401, "missing or wrong bearer token")
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                raise HTTPError(400, "body is not JSON")
            path, _, qs = target.partition("?")
            payload = await self._route(method, path, {k: v[-1] for k, v in parse_qs(qs).items()},
                                        body)
        except HTTPError as e:
            status, payload = e.status, {"error": str(e)}
        except (KeyError, ValueError, TypeError, BackupError) as e:
            status, payload = 400, {"error": f"{type(e).__name__}: {e}"}
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        except Exception as e:
            log.exception("local API request failed")
            status, payload = 502, {"error": f"{type(e).__name__}: {e}"}
        data = json.dumps(payload, indent=1).encode()
        head = (f"HTTP/1.1 {status} {REASONS.get(status, '')}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        with contextlib.suppress(Exception):
            writer.write(head.encode() + data)
            await writer.drain()
        writer.close()

    async def _route(self, method, path, q, body):
        a = self.agent
        routes = {
            ("GET", "/v1/health"): lambda: {"ok": True, "node": a.id},
            ("GET", "/v1/members"): lambda: {"self": a.id, "members": a.members.snapshot()},
            ("GET", "/v1/events"): lambda: [e for e in a.events
                                            if e["seq"] > int(q.get("after", 0))][-int(q.get("limit", 100)):],
            ("POST", "/v1/call"): lambda: a.call(body["node"], body["name"], body.get("args"),
                                                 body.get("timeout")),
            ("POST", "/v1/broadcast"): lambda: a.broadcast(body["topic"], body.get("data")),
            ("POST", "/v1/place"): lambda: a.place(body.get("need"), body.get("roles"),
                                                   body.get("region")),
            ("GET", "/v1/backups"): lambda: a.list_backups(),
            ("POST", "/v1/backups/replicate"): lambda: a.replicate(body["path"], body.get("name"),
                                                                   body.get("copies", 1)),
            ("POST", "/v1/backups/restore"): lambda: a.restore(body["node"], body["name"],
                                                               body["dest"], body.get("origin")),
            ("POST", "/v1/backups/delete"): lambda: a.delete_backup(body["node"], body["name"]),
        }
        fn = routes.get((method, path))
        if fn is None:
            if any(p == path for _, p in routes):
                raise HTTPError(405, "method not allowed")
            raise HTTPError(404, "no such route")
        result = fn()
        if asyncio.iscoroutine(result):
            result = await result
        return result
