"""Northbound Mesh: the control layer that links every Northbound Hosting node.

Each dedicated server runs one agent. Agents find each other through seed
addresses, share membership and live resource stats over gossip, detect
failed nodes, relay RPC calls and events, pick the best node for new game
servers, and replicate backups to other machines. All node-to-node traffic
is mutual-TLS with certificates issued by the cluster's own CA.
"""

__version__ = "0.1.0"
