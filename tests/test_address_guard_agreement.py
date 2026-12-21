"""The address guard exists twice -- in core.notify and in settings.settings_connections.

Both copies are byte-identical today, and both are load-bearing: one protects webhook and
notification targets, the other protects connection/webhook settings, and each runs in a context
the other cannot be imported from (``notify`` is a stdlib-only leaf; ``settings_connections``
brings in the settings registry). Until they share one implementation, this test pins that they
answer the same way, so a fix applied to one copy cannot silently leave the other open.

Synthetic addresses only: the reserved documentation ranges and the metadata endpoints every
cloud provider documents.
"""

import ipaddress

import pytest

from dubtitlerr.core import notify
from dubtitlerr.settings import settings_connections as sc

# (host, refused?) -- refused means link-local or a cloud metadata endpoint, however it is spelled.
HOSTS = [
    ("169.254.169.254", True),
    ("169.254.0.1", True),
    ("100.100.100.200", True),
    ("[fd00:ec2::254]", True),
    ("[fe80::1]", True),
    ("[::ffff:169.254.169.254]", True),  # IPv4-mapped
    ("[2002:a9fe:a9fe::1]", True),  # 6to4 wrapping 169.254.169.254
    ("[64:ff9b::a9fe:a9fe]", True),  # NAT64 /96 wrapping 169.254.169.254
    ("[64:ff9b:1::a9fe:a9fe]", True),  # NAT64 /48 wrapping 169.254.169.254
    ("2852039166", True),  # decimal spelling of 169.254.169.254
    ("0xA9FEA9FE", True),  # hex spelling
    ("169.254.43518", True),  # octal-ish last-octet spelling
    ("192.168.1.10", False),  # LAN stays allowed
    ("127.0.0.1", False),
    ("localhost", False),
    ("example.com", False),
]


@pytest.mark.parametrize("host, refused", HOSTS)
def test_both_copies_refuse_the_same_hosts(host, refused):
    url = f"http://{host}/hook"
    a = notify.host_problem(url)
    b = sc.host_problem(url)
    assert (a != "") is refused, f"notify said {a!r} for {host}"
    assert (b != "") is refused, f"settings_connections said {b!r} for {host}"
    assert a == b, f"the two copies disagree for {host}: {a!r} vs {b!r}"


ADDRESSES = [
    "169.254.169.254",
    "169.254.0.1",
    "100.100.100.200",
    "fd00:ec2::254",
    "fe80::1",
    "::ffff:169.254.169.254",
    "2002:a9fe:a9fe::1",
    "64:ff9b::a9fe:a9fe",
    "64:ff9b:1::a9fe:a9fe",
    "192.168.1.10",
    "127.0.0.1",
    "2001:db8::1",
]


@pytest.mark.parametrize("spelling", ADDRESSES)
def test_both_copies_classify_the_same_addresses(spelling):
    addr = ipaddress.ip_address(spelling)
    assert bool(notify._is_refused_address(addr)) == bool(sc._is_refused_address(addr))
    assert list(notify._unwrapped_addresses(addr)) == list(sc._unwrapped_addresses(addr))


def test_a_wrapped_address_is_seen_through_its_wrapper():
    """The point of unwrapping: an IPv4 endpoint hidden inside a v6 literal must still be refused."""
    for spelling in ("::ffff:169.254.169.254", "2002:a9fe:a9fe::1", "64:ff9b::a9fe:a9fe"):
        addr = ipaddress.ip_address(spelling)
        assert notify._is_refused_address(addr) is True
        assert sc._is_refused_address(addr) is True
