"""Node-to-node wire protocol over mutual TLS.

One request per connection. A frame is a 4-byte big-endian length followed by
a JSON header. If the header has "body_len" > 0, that many raw bytes follow
(used to stream backup files).
"""

import asyncio
import json
import ssl
import struct

from .config import split_hostport

MAX_HEADER = 4 << 20
CHUNK = 1 << 20


class ProtocolError(Exception):
    pass


class RemoteError(Exception):
    pass


def _ctx(purpose, ca, cert, key):
    ctx = ssl.SSLContext(purpose)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(cert, key)
    ctx.load_verify_locations(ca)
    if purpose == ssl.PROTOCOL_TLS_CLIENT:
        ctx.check_hostname = False   # nodes are named by certificate CN, checked below
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def server_context(ca, cert, key):
    return _ctx(ssl.PROTOCOL_TLS_SERVER, ca, cert, key)


def client_context(ca, cert, key):
    return _ctx(ssl.PROTOCOL_TLS_CLIENT, ca, cert, key)


def peer_identity(writer):
    cert = writer.get_extra_info("peercert") or {}
    for rdn in cert.get("subject", ()):
        for k, v in rdn:
            if k == "commonName":
                return v
    return None


async def write_frame(writer, header, body=None):
    data = json.dumps(header, separators=(",", ":")).encode()
    writer.write(struct.pack(">I", len(data)) + data)
    if body:
        writer.write(body)
    await writer.drain()


async def read_header(reader):
    (n,) = struct.unpack(">I", await reader.readexactly(4))
    if n > MAX_HEADER:
        raise ProtocolError("header too large")
    return json.loads(await reader.readexactly(n))


async def stream_file_out(writer, path, length):
    with open(path, "rb") as f:
        sent = 0
        while sent < length:
            chunk = await asyncio.to_thread(f.read, min(CHUNK, length - sent))
            if not chunk:
                raise ProtocolError("file shrank while sending")
            writer.write(chunk)
            await writer.drain()
            sent += len(chunk)


async def call(addr, ctx, method, params=None, *, expect_id=None, timeout=5.0,
               upload=None, download=None):
    """Call `method` on the node at addr. Returns the remote result.

    upload:   (path, length) to stream after the header.
    download: async callable(reader, length) that consumes a response body.
    expect_id: if given, the remote certificate must be "node:<expect_id>".
    """
    host, port = split_hostport(addr)
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=ctx, ssl_handshake_timeout=timeout), timeout)
    try:
        who = peer_identity(writer)
        if expect_id is not None and who != f"node:{expect_id}":
            raise ProtocolError(f"{addr} presented {who!r}, expected node:{expect_id}")
        body_len = upload[1] if upload else 0
        await asyncio.wait_for(
            write_frame(writer, {"method": method, "params": params or {}, "body_len": body_len}),
            timeout)
        if upload:
            await stream_file_out(writer, upload[0], upload[1])
        # uploads/downloads can take long; the header wait gets a generous limit
        resp = await asyncio.wait_for(read_header(reader), timeout if not upload else None)
        if not resp.get("ok"):
            raise RemoteError(resp.get("error", "unknown error"))
        blen = resp.get("body_len", 0)
        if blen:
            if download is None:
                raise ProtocolError("unexpected response body")
            await download(reader, blen)
        return resp.get("result")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
