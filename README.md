# northboundhosting

Northbound Hosting: game servers and cloud VMs on our own hardware.

| Folder | What it is |
|--------|------------|
| [`mesh/`](mesh/) | **nbmesh**, the agent that links every server: membership, health, RPC, placement and replicated backups over mutual TLS. See [mesh/README.md](mesh/README.md). |
| [`website/`](website/) | The public website (plain HTML and CSS, Hallmark Dusk theme). |

## Run the website locally

```bash
python3 -m http.server 3000 --directory website
```

Then open http://localhost:3000.

## Run the mesh tests

```bash
cd mesh && python3 -m unittest discover -s tests -v
```

## Never commit

The cluster CA key (`ca.key`) and any node's `node.key`. They are ignored in `.gitignore`; the CA lives offline on the NAS.
