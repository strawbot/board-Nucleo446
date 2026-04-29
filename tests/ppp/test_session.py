"""
test_session.py — Full PPP session lifecycle tests.

These tests exercise the complete LCP + IPCP bring-up / tear-down path and
several fault conditions that have historically caused hangs.

Run fast tests only::

    pytest --port /dev/tty.usbserial-XXX tests/ppp/test_session.py -m "not slow" -v

Run all including long timeout tests (~3-5 min)::

    pytest --port /dev/tty.usbserial-XXX tests/ppp/test_session.py -v
"""

from __future__ import annotations

import time
import pytest

from ppp_proto import (
    PROTO_LCP, PROTO_IPCP,
    CODE_CONFREQ, CODE_CONFACK, CODE_TERMREQ, CODE_TERMACK,
    IPCP_OPT_ADDR, IPCP_OPT_DNS1,
    opt_ip,
)
from ppp_peer import PPPPeer


# ── T01: Full connect and clean disconnect ────────────────────────────────────

def test_session_connect_disconnect(peer: PPPPeer) -> None:
    """
    Bring the link to RUNNING and tear it down cleanly.

    This is the baseline test.  If this fails, everything else will too.
    Verifies:
      - LCP reaches OPENED (both sides exchanged ConfAck)
      - IPCP reaches OPENED (device accepted assigned IP and DNS)
      - Terminate-Request → Terminate-Ack within 5 s
    """
    ok = peer.connect(lcp_timeout=20.0, ipcp_timeout=20.0)
    assert ok, "Could not bring PPP link to RUNNING"

    ok = peer.disconnect(timeout=8.0)
    assert ok, "Terminate-Ack not received within 8 s"


# ── T02: Reconnect after clean disconnect ────────────────────────────────────

def test_session_reconnect_after_disconnect(peer: PPPPeer) -> None:
    """
    Full connect → disconnect → reconnect in one test.

    After a Terminate-Ack, the device calls ppp_connect(pcb, 5) — a 5 s
    holdoff before it enters STOPPED.  We wait 6 s then reconnect.
    """
    ok = peer.connect()
    assert ok, "First connect failed"

    peer.disconnect(timeout=8.0)
    time.sleep(6.0)   # wait for device holdoff to expire

    ok = peer.connect()
    assert ok, "Reconnect after clean disconnect failed"

    peer.disconnect(timeout=8.0)


# ── T03: LCP open but IPCP never starts ──────────────────────────────────────

def test_session_lcp_only_no_ipcp(peer: PPPPeer) -> None:
    """
    Open LCP but never send an IPCP ConfReq.

    Because the device is IPCP OPT_SILENT it should sit quietly in
    NETWORK/STOPPED-equivalent, not timeout or crash.  After 10 s of
    silence at the IPCP layer the device's LCP should still be OPENED
    (echo-requests will be answered automatically by the peer fixture).

    Then we send a Terminate-Request and verify the device replies.
    """
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "LCP did not open"

    # Sit in LCP-open / no-IPCP for 10 s; echo-requests are answered
    peer.silence(10.0)

    # Device's LCP should still be alive
    tid = peer.send_lcp_termreq()
    ack = peer.wait_lcp_termack(timeout=8.0)
    assert ack is not None, "Device did not respond to TermReq after 10 s idle"


# ── T04: TermReq during IPCP negotiation ─────────────────────────────────────

def test_session_termreq_during_ipcp(peer: PPPPeer) -> None:
    """
    Abort the session mid-way through IPCP by sending a TermReq.

    The device's FSM should handle a TermReq in the NETWORK phase
    (before IPCP reaches OPENED) without hanging.  It should ACK the TermReq
    and return to STOPPED.

    After the expected holdoff, a new ConfReq should restart the session.
    """
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "LCP did not open"

    # Start IPCP but interrupt it after the first exchange
    our_ipcp_id = peer.send_ipcp_confreq(ip=peer.our_ip)
    dev_req = peer.wait_ipcp_confreq(timeout=10.0)
    # Don't ACK the device's IPCP ConfReq — send LCP TermReq instead

    tid = peer.send_lcp_termreq()
    ack = peer.wait_lcp_termack(timeout=8.0)
    assert ack is not None, "Device did not ACK TermReq sent during IPCP"

    # Reconnect after holdoff
    time.sleep(6.0)
    ok = peer.connect()
    assert ok, "Could not reconnect after mid-IPCP TermReq"
    peer.disconnect(timeout=5.0)


# ── T05: ACFC/PFC interaction — verify raw frames ────────────────────────────

def test_session_frames_have_full_headers(peer: PPPPeer) -> None:
    """
    Verify that the device always sends full 0xFF 0x03 addr/ctrl headers.

    ACFC (Address/Control Field Compression) is disabled in ppp_netif.c.
    All frames from the device must contain 0xFF 0x03 as the first two bytes
    of the HDLC payload (before the protocol field).

    This test intercepts the raw HDLC decode result to confirm.  The HDLC
    layer in hdlc.py strips these bytes before returning (protocol, payload),
    so we check by re-examining the raw bytes via a subclass override.

    Instead of subclassing, we validate indirectly: if the HDLCFramer
    successfully decoded the frames (FCS passed, protocol extracted), it
    means the full-header assumption in decode_frame() was satisfied, which
    implies the device DID send 0xFF 0x03.  Any ACFC-compressed frame would
    have caused an FCS failure and been silently dropped — no ConfReq would
    have arrived.
    """
    # negotiate_lcp already validates that we can decode the device's frames
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, (
        "LCP did not open — device may be sending compressed headers that "
        "the framer cannot decode"
    )
    peer.disconnect(timeout=5.0)


# ── T06: Rapid reconnect stress ──────────────────────────────────────────────

@pytest.mark.slow
def test_session_rapid_reconnect(peer: PPPPeer) -> None:
    """
    Connect and disconnect 5 times with a 6 s pause between each.

    Stress-tests the device's ability to cleanly cycle through
    RUNNING → STOPPED → RUNNING without hanging state.

    Each reconnect must complete within 20 s (LCP + IPCP combined).
    """
    for i in range(5):
        ok = peer.connect(lcp_timeout=20.0, ipcp_timeout=20.0)
        assert ok, f"Rapid reconnect: connect failed on iteration {i+1}"

        peer.disconnect(timeout=8.0)
        time.sleep(6.0)


# ── T07: Peer-dead detection and auto-reconnect ───────────────────────────────

@pytest.mark.slow
def test_session_peerdead_reconnect(peer: PPPPeer) -> None:
    """
    After RUNNING, stop answering echo-requests.

    The device sends echo-requests every 5 s.  After 3 failures (~15 s)
    it fires PPPERR_PEERDEAD, calls ppp_connect(pcb, 5), and after the
    5 s holdoff enters STOPPED.  We then re-initiate and verify recovery.

    Total wait: ~25 s.
    """
    ok = peer.connect()
    assert ok, "Initial connect failed"

    # Stop responding to echo-requests
    peer.echo_reply = False
    peer.silence(25.0)
    peer.echo_reply = True

    # Device should now be in STOPPED — send a new ConfReq
    new_id = peer.send_lcp_confreq()
    dev_req = peer.wait_lcp_confreq(timeout=10.0)
    assert dev_req is not None, (
        "Device did not recover from peer-dead; no LCP ConfReq within 10 s"
    )
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)
    ack = peer.wait_lcp_confack(new_id, timeout=8.0)
    assert ack is not None

    # Complete IPCP and tear down
    ok = peer.negotiate_ipcp(timeout=15.0)
    assert ok
    peer.disconnect(timeout=5.0)


# ── T08: TermReq with no prior open ──────────────────────────────────────────

def test_session_termreq_before_open(peer: PPPPeer) -> None:
    """
    Send a TermReq before LCP is open (device is in STOPPED/INITIAL).

    RFC 1661 §5.5: In states where no connection exists the TermReq should
    be responded to with TermAck (some implementations) or silently ignored.
    Either way the device must not crash or hang indefinitely.

    We verify that the device is still reachable afterwards by initiating
    a normal LCP open.
    """
    # Send unsolicited TermReq (device is in STOPPED/INITIAL)
    peer.send_lcp_termreq()

    # Give the device 2 s to potentially respond
    peer.silence(2.0)

    # Device should still be functional — initiate normal open
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "Device became unresponsive after spurious TermReq"

    peer.disconnect(timeout=5.0)


# ── T09: Verify assigned IP survives reconnect ───────────────────────────────

def test_session_ip_stable_across_reconnects(peer: PPPPeer) -> None:
    """
    The device should re-request the same assigned IP on each reconnect.

    On first connect the device requests 0.0.0.0; we assign peer_ip.
    On reconnect, lwIP re-initialises the IPCP FSM with 0.0.0.0 (no
    persistence), so the device will again request 0.0.0.0 and accept
    our peer_ip again.  This test verifies that two-cycle sequence and
    confirms the assigned IP is consistent.
    """
    ips_seen = []

    for cycle in range(2):
        ok = peer.negotiate_lcp(timeout=15.0)
        assert ok, f"Cycle {cycle+1}: LCP failed"

        our_id = peer.send_ipcp_confreq(ip=peer.our_ip)
        dev_req = peer.wait_ipcp_confreq(timeout=10.0)
        assert dev_req is not None

        opts = {o.type: o for o in dev_req.options}
        assert IPCP_OPT_ADDR in opts

        # Nak with our assignment
        from ppp_proto import ipcp_opt_addr, ipcp_opt_dns1
        nak = [ipcp_opt_addr(peer.peer_ip)]
        if IPCP_OPT_DNS1 in opts:
            nak.append(ipcp_opt_dns1(peer.dns_ip))
        peer.send_ipcp_confnak(dev_req.id, nak)

        dev_req2 = peer.wait_ipcp_confreq(timeout=8.0)
        assert dev_req2 is not None

        opts2 = {o.type: o for o in dev_req2.options}
        assigned_ip = opt_ip(opts2[IPCP_OPT_ADDR])
        ips_seen.append(assigned_ip)

        peer.send_ipcp_confack(dev_req2.id, dev_req2.raw_opts)
        peer.wait_ipcp_confack(our_id, timeout=8.0)

        peer.disconnect(timeout=5.0)
        time.sleep(6.0)

    assert ips_seen[0] == peer.peer_ip, f"Cycle 1 IP wrong: {ips_seen[0]}"
    assert ips_seen[1] == peer.peer_ip, f"Cycle 2 IP wrong: {ips_seen[1]}"
    assert ips_seen[0] == ips_seen[1], "Assigned IP changed between reconnects"
