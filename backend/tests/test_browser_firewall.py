import ipaddress

from druks.browser_firewall import BLOCKED_IPV4, REJECT, ruleset

BLOCKED = [ipaddress.IPv4Network(blocked) for blocked in BLOCKED_IPV4]


def is_private(address: ipaddress.IPv4Address) -> bool:
    """The rule of the secrets proxy."""
    return not address.is_global or address.is_multicast


def test_every_blocked_range_holds_only_private_addresses():
    for network in BLOCKED:
        assert is_private(network[0]), network
        assert is_private(network[-1]), network


def test_every_private_address_is_blocked():
    # Each /16 start, and each /24 start where the special ranges are narrower.
    starts = [ipaddress.IPv4Address(value << 16) for value in range(1 << 16)]
    for narrow in ("192.0.0.0/16", "198.51.0.0/16", "203.0.0.0/16"):
        starts += [subnet[0] for subnet in ipaddress.IPv4Network(narrow).subnets(new_prefix=24)]
    missing = [
        address
        for address in starts
        if is_private(address) and not any(address in network for network in BLOCKED)
    ]
    assert missing == []


def test_the_proxy_entry_is_accepted_before_the_reject():
    rules = ruleset("172.17.0.1:8080")

    for chain in rules.split("chain ")[1:]:
        assert chain.index("ip daddr 172.17.0.1 tcp dport 8080 accept") < chain.index(REJECT)
