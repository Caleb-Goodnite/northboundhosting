"""Cluster certificate authority, built on the openssl command line tool.

Every node gets a certificate whose common name is "node:<node_id>". The mesh
only accepts connections from certificates signed by the cluster CA, and it
checks that a node's certificate matches the node id it claims.
Keep ca.key offline (or at least off the game servers) once nodes are issued.
"""

import os
import re
import subprocess
import tempfile

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


def _run(args):
    r = subprocess.run(["openssl", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"openssl {args[0]} failed: {r.stderr.strip()}")


def init_ca(out_dir, name="Northbound Mesh CA", days=3650):
    os.makedirs(out_dir, exist_ok=True)
    key, crt = os.path.join(out_dir, "ca.key"), os.path.join(out_dir, "ca.crt")
    if os.path.exists(key):
        raise FileExistsError(f"{key} already exists; refusing to overwrite the cluster CA")
    old = os.umask(0o077)
    try:
        _run(["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
              "-nodes", "-keyout", key, "-out", crt, "-days", str(days), "-subj", f"/CN={name}",
              "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
              "-addext", "keyUsage=critical,keyCertSign,cRLSign",
              "-addext", "subjectKeyIdentifier=hash"])
    finally:
        os.umask(old)
    return key, crt


def issue(ca_dir, out_dir, node_id, ips=(), dns=(), days=825, prefix="node"):
    """Issue a node certificate (prefix "node") into out_dir as node.key / node.crt."""
    if not ID_RE.match(node_id):
        raise ValueError("node id must be letters, digits, '.', '_' or '-' (max 63)")
    ca_key, ca_crt = os.path.join(ca_dir, "ca.key"), os.path.join(ca_dir, "ca.crt")
    os.makedirs(out_dir, exist_ok=True)
    key, crt = os.path.join(out_dir, f"{prefix}.key"), os.path.join(out_dir, f"{prefix}.crt")
    sans = [f"IP:{ip}" for ip in ips] + [f"DNS:{d}" for d in dns]
    ext = ["basicConstraints=critical,CA:FALSE",
           "keyUsage=critical,digitalSignature",
           "extendedKeyUsage=serverAuth,clientAuth",
           "subjectKeyIdentifier=hash",
           "authorityKeyIdentifier=keyid,issuer"]
    if sans:
        ext.append("subjectAltName=" + ",".join(sans))
    old = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            csr, extf = os.path.join(tmp, "req.csr"), os.path.join(tmp, "ext.cnf")
            with open(extf, "w") as f:
                f.write("\n".join(ext) + "\n")
            _run(["req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                  "-keyout", key, "-out", csr, "-subj", f"/CN={prefix}:{node_id}"])
            _run(["x509", "-req", "-in", csr, "-CA", ca_crt, "-CAkey", ca_key,
                  "-CAcreateserial", "-out", crt, "-days", str(days), "-extfile", extf])
    finally:
        os.umask(old)
    return key, crt
