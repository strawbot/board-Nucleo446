"""
conftest.py — pytest fixtures for PPP hardware-in-the-loop tests.

Hardware configuration is passed via environment variables, which avoids
a pytest bootstrapping problem where custom --option flags are not yet
registered when pytest determines its rootdir.

Environment variables::

    PPP_PORT     Serial port path (required).  e.g. /dev/tty.usbserial-XXX
    PPP_BAUD     Baud rate (default: 921600)
    PPP_OUR_IP   Host end of the PPP link (default: 10.0.0.1)
    PPP_PEER_IP  IP address assigned to the device (default: 10.0.0.2)
    PPP_DNS_IP   DNS server offered to the device (default: 8.8.8.8)

Usage::

    export PPP_PORT=/dev/tty.usbserial-XXX
    python3 -m pytest -v -m "not slow"

    # Or inline:
    PPP_PORT=/dev/tty.usbserial-XXX python3 -m pytest -v -m "not slow"

    # Single test with frame logging:
    PPP_PORT=/dev/tty.usbserial-XXX python3 -m pytest -v -s test_lcp.py::test_lcp_normal_open

The *peer* fixture opens the port and flushes stale traffic.
The *connected_peer* fixture extends *peer* with LCP + IPCP already open.
"""

from __future__ import annotations

import logging
import os
import pytest

from ppp_peer import PPPPeer

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    format='%(asctime)s %(levelname)-5s %(message)s',
    datefmt='%H:%M:%S',
)
logging.getLogger('ppp_peer').setLevel(logging.DEBUG)


# ── Hardware config from environment ─────────────────────────────────────────

def _hw_config() -> dict:
    return {
        "port":    os.environ.get("PPP_PORT"),
        "baud":    int(os.environ.get("PPP_BAUD",    "921600")),
        "our_ip":  os.environ.get("PPP_OUR_IP",  "10.0.0.1"),
        "peer_ip": os.environ.get("PPP_PEER_IP", "10.0.0.2"),
        "dns_ip":  os.environ.get("PPP_DNS_IP",  "8.8.8.8"),
    }


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def peer():
    """
    Open a PPPPeer on the test serial port.

    Skips the test if PPP_PORT is not set.
    Flushes stale traffic from any previous session before yielding.
    The link is NOT negotiated; the test drives negotiation itself.
    """
    cfg = _hw_config()
    if cfg["port"] is None:
        pytest.skip("PPP_PORT not set — export PPP_PORT=/dev/tty.usbserial-XXX")

    p = PPPPeer(
        cfg["port"],
        baud=cfg["baud"],
        our_ip=cfg["our_ip"],
        peer_ip=cfg["peer_ip"],
        dns_ip=cfg["dns_ip"],
    )
    with p:
        stale = p.flush_rx(window=0.3)
        if stale:
            logging.getLogger("conftest").debug(
                "Flushed %d stale frame(s) before test", len(stale)
            )
        yield p


@pytest.fixture
def connected_peer(peer):
    """
    PPPPeer with LCP + IPCP already negotiated (link in RUNNING state).

    Sends Terminate-Request on teardown for a clean transition back to STOPPED.
    """
    ok = peer.connect()
    assert ok, "Failed to bring up PPP link before test"
    yield peer
    try:
        peer.disconnect(timeout=5.0)
    except Exception:
        pass
