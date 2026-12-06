#!/bin/sh
# Install the agent on a node. Run as root from the unpacked folder:
#   sudo sh deploy/install.sh
# Then put ca.crt, node.crt, node.key and config.json in /etc/nbmesh and
#   sudo systemctl enable --now nbmesh
set -eu
cd "$(dirname "$0")/.."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "python 3.10 or newer is required" >&2; exit 1; }
id nbmesh >/dev/null 2>&1 || useradd --system --home /var/lib/nbmesh --shell /usr/sbin/nologin nbmesh
install -d -m 755 /opt/nbmesh
rm -rf /opt/nbmesh/nbmesh
cp -r nbmesh /opt/nbmesh/
install -d -m 750 -o root -g nbmesh /etc/nbmesh
install -d -m 750 -o nbmesh -g nbmesh /var/lib/nbmesh
install -m 644 deploy/nbmesh.service /etc/systemd/system/nbmesh.service
cat > /usr/local/bin/nbmesh <<'SH'
#!/bin/sh
cd /opt/nbmesh && exec python3 -m nbmesh "$@"
SH
chmod 755 /usr/local/bin/nbmesh
systemctl daemon-reload
echo "installed. next: put ca.crt, node.crt, node.key, config.json in /etc/nbmesh"
echo "  chown root:nbmesh /etc/nbmesh/*; chmod 640 /etc/nbmesh/*"
echo "  systemctl enable --now nbmesh && nbmesh status"
