"""The ``browser-firewall`` service: keeps every browser container to public addresses.

drukbox puts each browser container on the bridge ``druks-browser``. This process runs
beside the Docker daemon, as root on the host network with ``NET_ADMIN``, and keeps an
nftables table of its own for that bridge. A rule names the bridge, so it holds before
the bridge exists. It loads no settings and no apps, so it needs no ``.env``.

``DRUKS_BROWSER_PROXY_ADDRESS`` is the one exception, as ``ip:port``: a browser egress
proxy on a private address. Empty means none.
"""

import ipaddress
import os
import subprocess
import time

BRIDGE = "druks-browser"
TABLE = "inet druks_browser"
CHECK_INTERVAL_SECONDS = 60
# The rule of the secrets proxy (``can_reach`` in drukbox): every IPv4 address that is
# not global, and multicast. A browser gets no IPv6 at all.
BLOCKED_IPV4 = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
# Reject, not drop: the launch check in session-launch passes only on this answer.
REJECT = "reject with icmpx type admin-prohibited"


def ruleset(proxy_address: str) -> str:
    """The nftables script that replaces the table in one transaction."""
    allow = ""
    if proxy_address:
        host, port = proxy_address.rsplit(":", 1)
        # A rule takes an address. A host name or a bad port raises here.
        allow = f"ip daddr {ipaddress.IPv4Address(host)} tcp dport {int(port)} accept"
    # Replies go out: Druks reaches the container's sshd through a published port.
    head = f'iifname != "{BRIDGE}" return\n    ct state established,related accept\n    {allow}'
    # One step before "filter": a host firewall's drop at "filter" (ufw's INPUT
    # policy) would end in a timeout, which the launch check refuses.
    return f"""table {TABLE}
delete table {TABLE}
table {TABLE} {{
  chain input {{
    type filter hook input priority filter - 1; policy accept;
    {head}
    {REJECT}
  }}
  chain forward {{
    type filter hook forward priority filter - 1; policy accept;
    {head}
    meta nfproto ipv6 {REJECT}
    ip daddr {{ {", ".join(BLOCKED_IPV4)} }} {REJECT}
  }}
}}
"""


def main() -> None:
    rules = ruleset(os.environ["DRUKS_BROWSER_PROXY_ADDRESS"])
    # Replace at start, so a changed allow entry lands.
    missing = True
    while True:
        if missing:
            subprocess.run(["nft", "-f", "-"], input=rules, text=True, check=True)
            print(f"browser-firewall: wrote table {TABLE}")
        time.sleep(CHECK_INTERVAL_SECONDS)
        # ``systemctl restart nftables`` flushes every table, this one too.
        listed = subprocess.run(["nft", "list", "table", *TABLE.split()], capture_output=True)
        missing = listed.returncode != 0


if __name__ == "__main__":
    main()
