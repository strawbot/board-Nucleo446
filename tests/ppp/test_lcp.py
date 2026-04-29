"""
test_lcp.py — LCP state machine tests.

All tests require a live device on the serial port specified via --port.
The device is expected to:
  - Run lwIP PPPoS with LCP OPT_SILENT (never sends first ConfReq).
  - Have ACFC and PFC disabled.
  - Have no authentication required.
  - Use LCP echo-interval 5 s, echo-fails 3 (→ ~15 s silence detects dead peer).

RFC 1661 state abbreviations used in comments:
  INITIAL / STARTING / CLOSED / STOPPED /
  CLOSING / STOPPING / REQSENT / ACKRCVD / ACKSENT / OPENED

Run all LCP tests::

    pytest --port /dev/tty.usbserial-XXX tests/ppp/test_lcp.py -v

Run a single test with frame logging::

    pytest --port /dev/tty.usbserial-XXX -v -s tests/ppp/test_lcp.py::test_lcp_normal_open
"""

from __future__ import annotations

import time
import pytest

from ppp_proto import (
    PROTO_LCP,
    CODE_CONFREQ, CODE_CONFACK, CODE_CONFNAK, CODE_CONFREJ,
    CODE_TERMREQ, CODE_TERMACK, CODE_ECHOREQ, CODE_ECHOREP,
    LCP_OPT_MAGIC, LCP_OPT_MRU, LCP_OPT_ACCM,
    Option,
    lcp_opt_mru, lcp_opt_accm, lcp_opt_magic,
    opt_magic,
    build_cp_packet, encode_options,
    build_echo_data,
)
from ppp_peer import PPPPeer


# ── T01: Normal LCP open ──────────────────────────────────────────────────────

def test_lcp_normal_open(peer: PPPPeer) -> None:
    """
    Happy-path LCP negotiation.

    Sequence:
      Peer   → ConfReq [MRU=1500, ACCM=0, Magic=X]
      Device → ConfReq [Magic=Y, ...]        (device wakes on receiving our req)
      Peer   → ConfAck (echo device's req)
      Device → ConfAck (accept our req)
      → LCP OPENED
    """
    our_id = peer.send_lcp_confreq()

    dev_req = peer.wait_lcp_confreq(timeout=8.0)
    assert dev_req is not None, "Device did not send LCP ConfReq"
    assert dev_req.code == CODE_CONFREQ

    # ACK the device's ConfReq verbatim (RFC 1661 §5.2)
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)

    # Wait for the device to ACK ours
    our_ack = peer.wait_lcp_confack(our_id, timeout=8.0)
    assert our_ack is not None, "Device did not ACK our LCP ConfReq"
    assert our_ack.id == our_id


# ── T02: Device magic number is unique ───────────────────────────────────────

def test_lcp_magic_number_unique(peer: PPPPeer) -> None:
    """
    The device's magic number must differ from ours.

    RFC 1661 §6.4: if the received magic equals the sent magic, the
    implementor must generate a new magic and re-send ConfReq.  This test
    verifies the device follows that rule by first sending a ConfReq with
    the same magic we intend to use, and checking the device sends back a
    different one.

    In practice the device picks a random magic at startup, so this test
    mostly validates that it actually sends a Magic option at all.
    """
    our_magic = 0xDEADBEEF
    our_id = peer.send_lcp_confreq(
        options=[lcp_opt_mru(1500), lcp_opt_magic(our_magic)]
    )

    dev_req = peer.wait_lcp_confreq(timeout=8.0)
    assert dev_req is not None, "Device did not send LCP ConfReq"

    # Find the magic option in the device's ConfReq
    magic_opts = [o for o in dev_req.options if o.type == LCP_OPT_MAGIC]
    assert magic_opts, "Device ConfReq contains no Magic option"
    dev_magic = opt_magic(magic_opts[0])
    assert dev_magic != our_magic, (
        f"Device echoed our magic 0x{our_magic:08X} — loop-back detected?"
    )

    # Clean up: ACK, wait for ACK
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)
    peer.wait_lcp_confack(our_id, timeout=8.0)


# ── T03: ConfNak round-trip (peer adjusts MRU) ───────────────────────────────

def test_lcp_confnak_mru(peer: PPPPeer) -> None:
    """
    Peer proposes an oversized MRU.  Device should Nak with a smaller value.

    We propose MRU=4096.  The lwIP device's maximum is 1500, so it should
    return ConfNak with MRU≤1500.  We then re-send with the suggested value
    and verify the negotiation completes.

    If the device does not Nak (it may simply ACK any MRU), we just verify
    that it ACKs our ConfReq — the important thing is no hang.
    """
    big_mru = 4096
    our_id = peer.send_lcp_confreq(
        options=[lcp_opt_mru(big_mru), lcp_opt_magic()]
    )

    # Device should send its own ConfReq AND either Nak or Ack ours
    dev_req  = peer.wait_lcp_confreq(timeout=8.0)
    assert dev_req is not None, "Device sent no LCP ConfReq"
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)

    # Now wait for a response to our ConfReq
    response = peer.recv_cp_code(PROTO_LCP, CODE_CONFNAK, timeout=4.0)
    if response and response.id == our_id:
        # Got a Nak — find the suggested MRU
        mru_opts = [o for o in response.options if o.type == LCP_OPT_MRU]
        assert mru_opts, "ConfNak contains no MRU option"
        import struct
        suggested_mru = struct.unpack('!H', mru_opts[0].value)[0]
        assert suggested_mru <= 1500

        # Re-send with suggested MRU and complete negotiation
        new_id = peer.send_lcp_confreq(
            options=[lcp_opt_mru(suggested_mru), lcp_opt_magic()]
        )
        ack = peer.wait_lcp_confack(new_id, timeout=8.0)
        assert ack is not None, "Device did not ACK adjusted ConfReq"
    else:
        # Device ACKed our oversized MRU (permissive implementation)
        ack = peer.wait_lcp_confack(our_id, timeout=4.0)
        assert ack is not None, "Device neither Nak'd nor Ack'd our ConfReq"


# ── T04: ConfRej for unknown option ──────────────────────────────────────────

def test_lcp_confrej_unknown_option(peer: PPPPeer) -> None:
    """
    Peer includes a completely unknown LCP option (type 0x7F).

    RFC 1661 §5.4: unrecognised options must be rejected.  The device
    should send ConfRej containing the unknown option, not ConfNak or ConfAck.
    """
    unknown_opt = Option(0x7F, b'\x00\x01')   # fictitious option type
    our_id = peer.send_lcp_confreq(
        options=[lcp_opt_mru(1500), lcp_opt_magic(), unknown_opt]
    )

    dev_req = peer.wait_lcp_confreq(timeout=8.0)
    assert dev_req is not None
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)

    rej = peer.recv_cp_code(PROTO_LCP, CODE_CONFREJ, timeout=6.0)
    assert rej is not None, "Device did not send ConfRej for unknown option"
    assert rej.id == our_id
    rej_types = {o.type for o in rej.options}
    assert 0x7F in rej_types, "ConfRej does not include the unknown option type"

    # Re-send without the rejected option and finish negotiation
    new_id = peer.send_lcp_confreq(
        options=[lcp_opt_mru(1500), lcp_opt_magic()]
    )
    ack = peer.wait_lcp_confack(new_id, timeout=8.0)
    assert ack is not None, "Device did not ACK cleaned-up ConfReq"


# ── T05: Terminate after open ─────────────────────────────────────────────────

def test_lcp_terminate_from_opened(peer: PPPPeer) -> None:
    """
    After LCP opens, peer sends TermReq.  Device must respond with TermAck.

    RFC 1661 §5.5: a TermReq in OPENED causes the FSM to move to CLOSING
    and send TermAck.
    """
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "LCP negotiation did not complete"

    tid = peer.send_lcp_termreq()
    ack = peer.wait_lcp_termack(timeout=8.0)
    assert ack is not None, "Device did not send TermAck"


# ── T06: Terminate-Request from device ───────────────────────────────────────

def test_lcp_respond_to_device_termreq(peer: PPPPeer) -> None:
    """
    After LCP opens, let the device initiate termination and respond correctly.

    This test can't force the device to send TermReq by itself.  Instead it
    sends a TermReq itself and verifies the TermAck arrives — then sends
    another TermReq on behalf of the test to verify the link really did go
    down and the device is back in STOPPED waiting for a new ConfReq.

    A subsequent ConfReq after the disconnect should cause the device to
    respond (it wakes from STOPPED).
    """
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "LCP did not open"

    # Bring it down
    peer.send_lcp_termreq()
    peer.wait_lcp_termack(timeout=8.0)

    # Give the device a moment to reach STOPPED / HOLDOFF
    time.sleep(6.0)

    # Re-initiate — device should respond from STOPPED
    new_id = peer.send_lcp_confreq()
    dev_req2 = peer.wait_lcp_confreq(timeout=10.0)
    assert dev_req2 is not None, (
        "Device did not re-enter STOPPED and respond to new ConfReq"
    )
    peer.send_lcp_confack(dev_req2.id, dev_req2.raw_opts)
    ack2 = peer.wait_lcp_confack(new_id, timeout=8.0)
    assert ack2 is not None, "Device did not ACK new ConfReq after reconnect"


# ── T07: Retransmit on silence ────────────────────────────────────────────────

def test_lcp_retransmit_on_silence(peer: PPPPeer) -> None:
    """
    Peer sends ConfReq then goes silent for one retransmit timeout (~3 s).

    RFC 1661 §4.6: the device must retransmit ConfReq after the timer expires.
    lwIP default restart-timer is 3 s, max-retransmit 10.

    We send our ConfReq, immediately ACK the device's ConfReq to wake it up,
    then ignore the device's ACK to our ConfReq.  After one retransmit period
    the device should re-send its own ConfReq OR retransmit its ACK — either
    way, traffic must arrive within 6 s.
    """
    our_id = peer.send_lcp_confreq()

    dev_req = peer.wait_lcp_confreq(timeout=8.0)
    assert dev_req is not None, "Device did not send LCP ConfReq"
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)

    # Deliberately ignore any ACK to our ConfReq.
    # The device will either resend ConfAck or retransmit its own ConfReq.
    # Either means the FSM is alive.
    time.sleep(1.0)     # let first response arrive and be ignored

    # Now wait for any LCP activity within 6 s
    pkt = peer.recv_cp(PROTO_LCP, timeout=6.0)
    assert pkt is not None, (
        "No LCP activity within 6 s — device appears to have stalled"
    )


# ── T08: Echo-Request / Echo-Reply ────────────────────────────────────────────

def test_lcp_echo(peer: PPPPeer) -> None:
    """
    After LCP opens, peer sends Echo-Request and checks for Echo-Reply.

    RFC 1661 §5.8: the device must respond to Echo-Requests with Echo-Replies
    carrying the same ID and the device's own magic number in the data field.
    """
    ok = peer.negotiate_lcp(timeout=15.0)
    assert ok, "LCP negotiation failed"

    # Temporarily disable auto-reply so the test can inspect manually
    peer.echo_reply = False
    eid = peer.send_lcp_echoreq()

    rep = peer.recv_cp_code(PROTO_LCP, CODE_ECHOREP, timeout=5.0)
    peer.echo_reply = True

    assert rep is not None, "Device did not send Echo-Reply"
    assert rep.id == eid, f"Echo-Reply id={rep.id} != sent id={eid}"

    # Clean up
    peer.send_lcp_termreq()
    peer.wait_lcp_termack(timeout=5.0)


# ── T09: Simultaneous ConfReq (both sides send at once) ──────────────────────

def test_lcp_simultaneous_open(peer: PPPPeer) -> None:
    """
    Verify the device handles a simultaneous open correctly.

    Because the device is OPT_SILENT it never sends first, but once we
    send our ConfReq it wakes and sends its own ConfReq.  The test ACKs the
    device's ConfReq before receiving the ACK to ours — simulating the case
    where both sides have sent ConfReqs and are each waiting for ACKs.

    RFC 1661 §4.1 Table 3 event RCR+ in REQSENT/ACKRCVD: the FSM sends
    ConfAck and goes to ACKSENT.  LCP should still reach OPENED.
    """
    # Send ConfReq with retransmit — the device may be in its post-disconnect
    # holdoff (≤ 5 s) and silently discard the first packet.  Poll in 3 s
    # windows and retransmit with the same ID until we see the device's
    # own ConfReq (which it sends as soon as it exits STOPPED and receives ours).
    deadline_init = time.monotonic() + 15.0
    our_id  = peer.send_lcp_confreq()
    dev_req = peer.wait_lcp_confreq(timeout=3.0)
    while dev_req is None and time.monotonic() < deadline_init:
        our_id  = peer.send_lcp_confreq(pkt_id=our_id)
        dev_req = peer.wait_lcp_confreq(timeout=3.0)
    assert dev_req is not None, "Device did not send LCP ConfReq"

    # ACK device's req immediately (before waiting for ACK to ours)
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)

    # Now wait for ACK to our req
    our_ack = peer.wait_lcp_confack(our_id, timeout=8.0)
    assert our_ack is not None, "Device did not ACK our ConfReq (simultaneous open)"


# ── T10: LCP keepalive — device detects silent peer ──────────────────────────

@pytest.mark.slow
def test_lcp_keepalive_peerdead(peer: PPPPeer) -> None:
    """
    After LCP + IPCP open, stop responding and wait for the device to
    detect peer-dead and re-send a fresh LCP ConfReq.

    Device config: echo-interval=5 s, echo-fails=3 → ~15-20 s to detect.
    After detection the device calls ppp_connect(pcb, 5) — 5 s holdoff —
    then sits in STOPPED.  A new ConfReq from the peer should re-establish.

    Total wait: up to 30 s.  Mark @pytest.mark.slow and exclude from fast
    runs with: pytest -m "not slow" ...
    """
    ok = peer.connect(lcp_timeout=20.0, ipcp_timeout=20.0)
    assert ok, "Could not bring up link"

    # Stop responding — device will send echo-requests with no reply
    # Use silence() which still drains but never sends echo-replies
    peer.echo_reply = False
    peer.silence(25.0)   # 25 s: enough for 3 missed echoes + holdoff
    peer.echo_reply = True

    # Device should now be in STOPPED, waiting for a new ConfReq
    new_id = peer.send_lcp_confreq()
    dev_req = peer.wait_lcp_confreq(timeout=10.0)
    assert dev_req is not None, (
        "Device did not re-enter STOPPED after peer-dead timeout"
    )
    peer.send_lcp_confack(dev_req.id, dev_req.raw_opts)
    ack = peer.wait_lcp_confack(new_id, timeout=8.0)
    assert ack is not None, "Device did not ACK ConfReq after recovery"
