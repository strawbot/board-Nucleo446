"""
ppp_peer.py — Driven PPP peer for hardware-in-the-loop testing.

PPPPeer acts as the host side of a PPPoS link and is designed to be driven
explicitly by test code.  Unlike a real pppd instance, every state transition
is triggered by a direct method call, so tests can inject any sequence of
events including silence, malformed options, and mid-session terminates.

Device assumptions (STM32F446 + lwIP PPPoS):
  - LCP OPT_SILENT: device never sends first ConfReq; peer must initiate.
  - IPCP OPT_SILENT: same for IPCP.
  - ACFC and PFC disabled: frames always carry 0xFF 0x03 and 2-byte protocol.
  - No authentication.
  - Device requests IPCP option 0x81 (Primary DNS) when ms-dns is configured.
  - LCP keepalive: echo-request every 5 s, 3 failures → PPPERR_PEERDEAD.

Typical test flow::

    with PPPPeer("/dev/tty.usbserial-XXX") as p:
        p.negotiate_lcp()
        p.negotiate_ipcp()
        # link is now up — device is at RUNNING
        p.disconnect()

Lower-level flow (for fault injection)::

    with PPPPeer("/dev/tty.usbserial-XXX") as p:
        my_id = p.send_lcp_confreq()
        dev_req = p.wait_lcp_confreq()
        # ... decide what to ack/nak/rej ...
        p.send_lcp_confack(dev_req.id, dev_req.raw_opts)
        # wait for device to ack our req
        p.wait_lcp_confack(my_id)
"""

from __future__ import annotations

import logging
import os
import struct
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import serial

from hdlc import HDLCFramer, encode_frame, ACCM_DEFAULT
from ppp_proto import (
    PROTO_LCP, PROTO_IPCP, PROTO_IP,
    CODE_CONFREQ, CODE_CONFACK, CODE_CONFNAK, CODE_CONFREJ,
    CODE_TERMREQ, CODE_TERMACK, CODE_ECHOREQ, CODE_ECHOREP,
    Option, encode_options, decode_options,
    lcp_opt_mru, lcp_opt_accm, lcp_opt_magic,
    ipcp_opt_addr, ipcp_opt_dns1,
    IPCP_OPT_ADDR, IPCP_OPT_DNS1, IPCP_OPT_DNS2,
    LCP_OPT_MAGIC,
    build_cp_packet, parse_cp_packet,
    build_echo_data, parse_echo_magic,
    opt_magic, opt_ip,
    code_name,
    format_cp_frame,
)

log = logging.getLogger(__name__)


# ── Received-packet dataclass ─────────────────────────────────────────────────

@dataclass
class CPPacket:
    """A parsed Control Protocol packet (LCP or IPCP)."""
    proto:    int
    code:     int
    id:       int
    raw_opts: bytes           # raw options bytes from the data field
    options:  List[Option] = field(default_factory=list)

    @classmethod
    def from_payload(cls, proto: int, payload: bytes) -> Optional['CPPacket']:
        result = parse_cp_packet(payload)
        if result is None:
            return None
        code, pkt_id, data = result
        opts = decode_options(data) if code in (
            CODE_CONFREQ, CODE_CONFACK, CODE_CONFNAK, CODE_CONFREJ
        ) else []
        return cls(proto=proto, code=code, id=pkt_id, raw_opts=data, options=opts)


# ── PPPPeer ───────────────────────────────────────────────────────────────────

class PPPPeer:
    """
    Driven PPP peer for testing embedded PPPoS devices.

    Parameters
    ----------
    port : str
        Serial port path (e.g. "/dev/tty.usbserial-XXX" or "COM3").
    baud : int
        Baud rate; must match the device (default 115200).
    our_ip : str
        IP address we propose for ourselves (host end of the link).
    peer_ip : str
        IP address we assign to the device when it requests 0.0.0.0.
    dns_ip : str
        DNS address we offer when the device requests option 0x81.
    echo_reply : bool
        If True (default), automatically respond to LCP Echo-Requests from
        the device.  Set False to simulate a silent host for timeout tests.
    log_frames : bool
        If True, log every sent/received frame at DEBUG level.
    read_timeout : float
        Serial read timeout in seconds (keep small; 0.05 s is fine).
    """

    def __init__(
        self,
        port:         str,
        baud:         int   = 921600,
        our_ip:       str   = "10.0.0.1",
        peer_ip:      str   = "10.0.0.2",
        dns_ip:       str   = "8.8.8.8",
        echo_reply:   bool  = True,
        log_frames:   bool  = True,
        read_timeout: float = 0.05,
    ) -> None:
        self.port         = port
        self.baud         = baud
        self.our_ip       = our_ip
        self.peer_ip      = peer_ip
        self.dns_ip       = dns_ip
        self.echo_reply   = echo_reply
        self.log_frames   = log_frames
        self.read_timeout = read_timeout

        self._serial:  Optional[serial.Serial] = None
        self._framer:  HDLCFramer              = HDLCFramer()
        self._rx_buf:  List[Tuple[int, bytes]] = []   # (proto, payload)
        self._our_magic: int = 0
        self._id_counter: int = 1

    # ── Context manager ───────────────────────────────────────────────────────

    def open(self) -> 'PPPPeer':
        self._serial = serial.Serial(
            self.port, self.baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self.read_timeout,
        )
        self._our_magic = int.from_bytes(os.urandom(4), 'big')
        log.info("PPPPeer: opened %s @ %d  magic=0x%08X",
                 self.port, self.baud, self._our_magic)
        return self

    def close(self) -> None:
        if self._serial and self._serial.is_open:
            self._serial.close()
            log.info("PPPPeer: closed %s", self.port)

    def __enter__(self) -> 'PPPPeer':
        return self.open()

    def __exit__(self, *_) -> None:
        self.close()

    # ── ID management ─────────────────────────────────────────────────────────

    def _next_id(self) -> int:
        i = self._id_counter
        self._id_counter = (self._id_counter % 255) + 1
        return i

    # ── Low-level send ────────────────────────────────────────────────────────

    def send_frame(self, protocol: int, payload: bytes) -> None:
        """Send a single PPP frame over the serial port."""
        frame = encode_frame(protocol, payload, accm=ACCM_DEFAULT)
        assert self._serial is not None, "PPPPeer not open"
        self._serial.write(frame)
        if self.log_frames:
            if protocol in (PROTO_LCP, PROTO_IPCP):
                log.debug("TX  %s", format_cp_frame(protocol, payload))
            else:
                log.debug("TX  proto=0x%04X len=%d", protocol, len(payload))

    # ── Low-level recv ────────────────────────────────────────────────────────

    def _pump(self) -> None:
        """Read any available serial bytes into the framer and buffer."""
        assert self._serial is not None
        chunk = self._serial.read(256)
        if chunk:
            self._framer.push(chunk)
        for proto, payload in self._framer.drain():
            if self.log_frames:
                if proto in (PROTO_LCP, PROTO_IPCP):
                    log.debug("RX  %s", format_cp_frame(proto, payload))
                else:
                    log.debug("RX  proto=0x%04X len=%d", proto, len(payload))

            # Auto-reply to LCP Echo-Requests if enabled.
            if proto == PROTO_LCP and self.echo_reply:
                parsed = parse_cp_packet(payload)
                if parsed and parsed[0] == CODE_ECHOREQ:
                    _, req_id, data = parsed
                    magic = parse_echo_magic(data)
                    self._send_lcp_echorep(req_id, magic)
                    continue   # don't add echo-reqs to the receive buffer

            self._rx_buf.append((proto, payload))

    def recv_frame(self, timeout: float = 5.0) -> Optional[Tuple[int, bytes]]:
        """
        Block until one frame arrives or *timeout* seconds elapse.

        Returns (proto, payload) or None on timeout.
        Silently handles LCP Echo-Requests in the background (if echo_reply).
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._pump()
            if self._rx_buf:
                return self._rx_buf.pop(0)
            time.sleep(0.005)
        return None

    def recv_cp(self, proto: int, timeout: float = 5.0) -> Optional[CPPacket]:
        """
        Block until a CP frame for *proto* arrives or *timeout* elapses.

        Frames for other protocols are kept in the receive buffer.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._pump()
            for i, (p, payload) in enumerate(self._rx_buf):
                if p == proto:
                    self._rx_buf.pop(i)
                    return CPPacket.from_payload(proto, payload)
            time.sleep(0.005)
        return None

    def recv_cp_code(self, proto: int, code: int,
                     timeout: float = 5.0) -> Optional[CPPacket]:
        """
        Block until a specific code arrives for *proto*.

        Other CP frames for the same protocol accumulate in the buffer.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._pump()
            for i, (p, payload) in enumerate(self._rx_buf):
                if p == proto:
                    pkt = CPPacket.from_payload(proto, payload)
                    if pkt and pkt.code == code:
                        self._rx_buf.pop(i)
                        return pkt
                    # Wrong code for right proto: leave in buffer for now
            time.sleep(0.005)
        return None

    # ── LCP send helpers ──────────────────────────────────────────────────────

    def send_lcp_confreq(
        self,
        options: Optional[List[Option]] = None,
        pkt_id:  Optional[int]          = None,
    ) -> int:
        """
        Send an LCP Configure-Request.

        Default options: MRU=1500, ACCM=0x00000000 (propose no escaping),
        Magic=<random>.  Pass *options* to override completely.

        Returns the packet ID so the caller can match the Ack.
        """
        if options is None:
            # Don't propose ACCM — lwIP NAKs ACCM=0 (its minimum is non-zero).
            # If the device NAKs ACCM via a ConfNak, negotiate_lcp adopts the
            # device's suggestion.  Not proposing it means the link uses the
            # RFC 1661 default (0xFFFFFFFF) which both sides always honour.
            options = [
                lcp_opt_mru(1500),
                lcp_opt_magic(self._our_magic),
            ]
        if pkt_id is None:
            pkt_id = self._next_id()
        payload = build_cp_packet(CODE_CONFREQ, pkt_id, encode_options(options))
        self.send_frame(PROTO_LCP, payload)
        return pkt_id

    def send_lcp_confack(self, pkt_id: int, raw_opts: bytes) -> None:
        """Send LCP Configure-Ack, echoing *raw_opts* verbatim (RFC 1661 §5.2)."""
        payload = build_cp_packet(CODE_CONFACK, pkt_id, raw_opts)
        self.send_frame(PROTO_LCP, payload)

    def send_lcp_confnak(self, pkt_id: int, options: List[Option]) -> None:
        """Send LCP Configure-Nak with suggested alternative options."""
        payload = build_cp_packet(CODE_CONFNAK, pkt_id, encode_options(options))
        self.send_frame(PROTO_LCP, payload)

    def send_lcp_confrej(self, pkt_id: int, options: List[Option]) -> None:
        """Send LCP Configure-Reject for unrecognised options."""
        payload = build_cp_packet(CODE_CONFREJ, pkt_id, encode_options(options))
        self.send_frame(PROTO_LCP, payload)

    def send_lcp_termreq(self, pkt_id: Optional[int] = None) -> int:
        """Send LCP Terminate-Request.  Returns the packet ID."""
        if pkt_id is None:
            pkt_id = self._next_id()
        payload = build_cp_packet(CODE_TERMREQ, pkt_id, b'bye')
        self.send_frame(PROTO_LCP, payload)
        return pkt_id

    def send_lcp_termack(self, pkt_id: int) -> None:
        """Send LCP Terminate-Ack."""
        payload = build_cp_packet(CODE_TERMACK, pkt_id, b'')
        self.send_frame(PROTO_LCP, payload)

    def send_lcp_echoreq(self, pkt_id: Optional[int] = None) -> int:
        """Send LCP Echo-Request.  Returns the packet ID."""
        if pkt_id is None:
            pkt_id = self._next_id()
        payload = build_cp_packet(CODE_ECHOREQ, pkt_id,
                                  build_echo_data(self._our_magic))
        self.send_frame(PROTO_LCP, payload)
        return pkt_id

    def _send_lcp_echorep(self, pkt_id: int, peer_magic: int) -> None:
        """Internal: send LCP Echo-Reply (used by auto-responder)."""
        payload = build_cp_packet(CODE_ECHOREP, pkt_id,
                                  build_echo_data(peer_magic))
        self.send_frame(PROTO_LCP, payload)

    # ── IPCP send helpers ─────────────────────────────────────────────────────

    def send_ipcp_confreq(
        self,
        ip:     Optional[str]       = None,
        options: Optional[List[Option]] = None,
        pkt_id: Optional[int]       = None,
    ) -> int:
        """
        Send an IPCP Configure-Request proposing our IP address.

        Default: propose *our_ip*.  Pass *options* to override completely.
        Returns the packet ID.
        """
        if options is None:
            options = [ipcp_opt_addr(ip or self.our_ip)]
        if pkt_id is None:
            pkt_id = self._next_id()
        payload = build_cp_packet(CODE_CONFREQ, pkt_id, encode_options(options))
        self.send_frame(PROTO_IPCP, payload)
        return pkt_id

    def send_ipcp_confack(self, pkt_id: int, raw_opts: bytes) -> None:
        """Send IPCP Configure-Ack, echoing *raw_opts* verbatim."""
        payload = build_cp_packet(CODE_CONFACK, pkt_id, raw_opts)
        self.send_frame(PROTO_IPCP, payload)

    def send_ipcp_confnak(self, pkt_id: int, options: List[Option]) -> None:
        """Send IPCP Configure-Nak with suggested values."""
        payload = build_cp_packet(CODE_CONFNAK, pkt_id, encode_options(options))
        self.send_frame(PROTO_IPCP, payload)

    def send_ipcp_confrej(self, pkt_id: int, options: List[Option]) -> None:
        """Send IPCP Configure-Reject for unsupported options."""
        payload = build_cp_packet(CODE_CONFREJ, pkt_id, encode_options(options))
        self.send_frame(PROTO_IPCP, payload)

    # ── LCP wait helpers ──────────────────────────────────────────────────────

    def wait_lcp_confreq(self, timeout: float = 8.0) -> Optional[CPPacket]:
        """Block until the device sends an LCP ConfReq."""
        return self.recv_cp_code(PROTO_LCP, CODE_CONFREQ, timeout)

    def wait_lcp_confack(self, pkt_id: int,
                         timeout: float = 8.0) -> Optional[CPPacket]:
        """Block until we receive LCP ConfAck for *pkt_id*.

        If the device replies with ConfNak the suggested options are applied
        and a new ConfReq is sent; the method then waits for ConfAck on the
        new ID.  If the device replies with ConfRej the rejected options are
        removed and a clean ConfReq is re-sent.  If the device retransmits
        its own ConfReq it is ACK'd again.

        This makes callers robust to a NAK round from the device without
        requiring them to handle ConfNak/ConfRej explicitly.  Stale
        ConfAck/ConfNak/ConfRej packets (wrong ID) are silently discarded;
        other packet types (TermReq etc.) are placed back in the receive
        buffer so other callers can find them.

        Returns the ConfAck CPPacket, or None on timeout.
        """
        deadline  = time.monotonic() + timeout
        cur_id    = pkt_id
        cur_opts: Optional[List[Option]] = None  # None → use send_lcp_confreq defaults

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            pkt = self.recv_cp(PROTO_LCP, timeout=min(3.0, remaining))
            if pkt is None:
                # 3-second quiet window with no response — retransmit our
                # ConfReq with the same ID.  The device may have silently
                # dropped its fsm_sdata response (e.g. pbuf exhaustion right
                # after sending its own ConfReq); the retransmit hits the
                # device in REQSENT and causes it to re-run lcp_reqci.
                if time.monotonic() < deadline:
                    log.debug("wait_lcp_confack: no response — retransmitting "
                              "ConfReq id=%d", cur_id)
                    self.send_lcp_confreq(options=cur_opts, pkt_id=cur_id)
                continue

            if pkt.code == CODE_CONFACK:
                if pkt.id == cur_id:
                    return pkt
                log.debug("wait_lcp_confack: discarding stale ConfAck id=%d", pkt.id)

            elif pkt.code == CODE_CONFNAK:
                if pkt.id == cur_id:
                    log.debug("wait_lcp_confack: ConfNak id=%d — adjusting options "
                              "and retrying", cur_id)
                    cur_opts = self._apply_nak_suggestions(pkt.options, 0)
                    cur_id = self.send_lcp_confreq(cur_opts)
                else:
                    log.debug("wait_lcp_confack: discarding stale ConfNak id=%d", pkt.id)

            elif pkt.code == CODE_CONFREJ:
                if pkt.id == cur_id:
                    log.debug("wait_lcp_confack: ConfRej id=%d — removing rejected "
                              "options and retrying", cur_id)
                    # Re-send with minimal safe options; device will ACK these.
                    cur_opts = None   # reset to defaults
                    cur_id = self.send_lcp_confreq()
                else:
                    log.debug("wait_lcp_confack: discarding stale ConfRej id=%d", pkt.id)

            elif pkt.code == CODE_CONFREQ:
                # Device retransmitted its own ConfReq — ACK it again.
                log.debug("wait_lcp_confack: re-ACKing device ConfReq id=%d", pkt.id)
                self.send_lcp_confack(pkt.id, pkt.raw_opts)

            else:
                # TermReq, TermAck, CodeRej, … — put back for other callers.
                log.debug("wait_lcp_confack: re-queuing %s id=%d",
                          code_name(pkt.code), pkt.id)
                self._rx_buf.insert(
                    0, (PROTO_LCP, build_cp_packet(pkt.code, pkt.id, pkt.raw_opts))
                )

        log.warning("wait_lcp_confack: timed out (original id=%d, last id=%d)",
                    pkt_id, cur_id)
        return None

    def wait_lcp_termack(self, timeout: float = 8.0) -> Optional[CPPacket]:
        """Block until the device sends an LCP TermAck."""
        return self.recv_cp_code(PROTO_LCP, CODE_TERMACK, timeout)

    def wait_lcp_termreq(self, timeout: float = 8.0) -> Optional[CPPacket]:
        """Block until the device sends an LCP TermReq."""
        return self.recv_cp_code(PROTO_LCP, CODE_TERMREQ, timeout)

    # ── IPCP wait helpers ─────────────────────────────────────────────────────

    def wait_ipcp_confreq(self, timeout: float = 10.0) -> Optional[CPPacket]:
        """Block until the device sends an IPCP ConfReq."""
        return self.recv_cp_code(PROTO_IPCP, CODE_CONFREQ, timeout)

    def wait_ipcp_confack(self, pkt_id: int,
                          timeout: float = 8.0) -> Optional[CPPacket]:
        """Block until we receive an IPCP ConfAck for *pkt_id*."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pkt = self.recv_cp_code(PROTO_IPCP, CODE_CONFACK,
                                    timeout=deadline - time.monotonic())
            if pkt is None:
                return None
            if pkt.id == pkt_id:
                return pkt
        return None

    # ── High-level negotiation ────────────────────────────────────────────────

    def negotiate_lcp(self, timeout: float = 20.0) -> bool:
        """
        Run a full LCP negotiation as the active opener.

        Step 1: send our ConfReq (device is OPT_SILENT so we always go first).
        Step 2: wait for device's ConfReq, ACK it unconditionally.
        Step 3: wait for device's ConfAck to our ConfReq.

        Both conditions must be met before returning True — this ensures BOTH
        sides reach OPENED, not just the peer's side.

        The device may be in a 5-second reconnect holdoff (ppp_connect(pcb, 5))
        after the previous test's disconnect, which means it silently discards
        the first ConfReq.  We poll in 3-second windows and retransmit the same
        ConfReq ID if no LCP activity arrives, so the handshake completes as
        soon as the device exits holdoff and enters STOPPED.

        The device may also Nak our ACCM proposal.  We handle one round of
        Nak by re-sending with the device's preferred ACCM.

        Returns True when LCP reaches OPENED on both sides, False on timeout.
        """
        RETRY_INTERVAL = 3.0      # s — retransmit window when device is silent

        deadline      = time.monotonic() + timeout
        our_id        = self.send_lcp_confreq()
        our_accm      = 0x00000000    # what we proposed

        # Track both halves of the four-way handshake independently.
        dev_req_acked = False   # True once we've sent ConfAck for device's ConfReq
        our_req_acked = False   # True once device has sent ConfAck for our ConfReq

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            pkt = self.recv_cp(PROTO_LCP,
                               timeout=min(RETRY_INTERVAL, remaining))

            if pkt is None:
                # Poll window expired with no LCP traffic.
                # If our ConfReq hasn't been acked yet the device may still be
                # in holdoff or have missed our packet — retransmit same ID.
                if not our_req_acked and time.monotonic() < deadline:
                    log.debug("negotiate_lcp: no LCP activity — retransmit "
                              "ConfReq id=%d", our_id)
                    self.send_lcp_confreq(pkt_id=our_id)
                continue

            if pkt.code == CODE_CONFREQ:
                # Device sent its ConfReq — ACK it verbatim.
                log.debug("LCP: device ConfReq id=%d → ACK", pkt.id)
                self.send_lcp_confack(pkt.id, pkt.raw_opts)
                dev_req_acked = True
                if our_req_acked:
                    log.info("LCP: OPENED (both sides acked)")
                    return True

            elif pkt.code == CODE_CONFACK and pkt.id == our_id:
                our_req_acked = True
                if dev_req_acked:
                    log.info("LCP: OPENED (device acked our ConfReq id=%d)", our_id)
                    return True
                else:
                    # Got device's ConfAck before seeing its ConfReq — the
                    # device's ConfReq was sent before we connected (or was
                    # lost).  Keep the loop running; the device will retransmit
                    # its ConfReq when its retransmit timer fires (~3 s).
                    log.debug("LCP: ConfAck id=%d received before device ConfReq "
                              "— waiting for device ConfReq (retransmit in ~3 s)",
                              our_id)

            elif pkt.code == CODE_CONFNAK and pkt.id == our_id:
                # Device wants different option values.  Accept the suggestions
                # and re-send ConfReq with a fresh ID.
                log.debug("LCP: ConfNak id=%d, adjusting options", our_id)
                new_opts = self._apply_nak_suggestions(pkt.options, our_accm)
                our_id = self.send_lcp_confreq(new_opts)
                our_req_acked = False   # reset: new ConfReq needs a new Ack

            elif pkt.code == CODE_CONFREJ and pkt.id == our_id:
                # Device rejected some options — remove them and retry.
                log.debug("LCP: ConfRej id=%d, removing rejected options", our_id)
                rejected_types = {opt.type for opt in pkt.options}
                new_opts = [
                    lcp_opt_mru(1500),
                    lcp_opt_magic(self._our_magic),
                ]
                # Drop ACCM if rejected
                if 0x02 not in rejected_types:
                    new_opts.insert(1, lcp_opt_accm(our_accm))
                our_id = self.send_lcp_confreq(new_opts)
                our_req_acked = False   # reset: new ConfReq needs a new Ack

        log.warning("negotiate_lcp: timed out")
        return False

    def _apply_nak_suggestions(
        self,
        nak_opts: List[Option],
        current_accm: int,
    ) -> List[Option]:
        """Build a new ConfReq option list incorporating Nak suggestions."""
        new_opts: List[Option] = []
        nak_by_type = {opt.type: opt for opt in nak_opts}

        # MRU: use suggested value or keep 1500
        mru_val = 1500
        if 0x01 in nak_by_type:
            try:
                mru_val = struct.unpack('!H', nak_by_type[0x01].value)[0]
            except Exception:
                pass
        new_opts.append(lcp_opt_mru(mru_val))

        # ACCM: only include if the device specifically NAK'd it.
        # Don't re-introduce ACCM=0 on every ConfNak round-trip — lwIP rejects
        # ACCM=0 with its own ConfNak, creating a loop.
        if 0x02 in nak_by_type:
            try:
                accm_val = struct.unpack('!I', nak_by_type[0x02].value)[0]
            except Exception:
                accm_val = 0xFFFFFFFF
            new_opts.append(lcp_opt_accm(accm_val))

        # Magic: if the device NAK'd our magic (loop-back detection), generate
        # a fresh random value; otherwise keep our fixed magic.  Never adopt
        # the device's suggested magic as ours.
        if LCP_OPT_MAGIC in nak_by_type:
            new_opts.append(lcp_opt_magic())   # fresh random
        else:
            new_opts.append(lcp_opt_magic(self._our_magic))
        return new_opts

    def negotiate_ipcp(self, timeout: float = 20.0) -> bool:
        """
        Run a full IPCP negotiation.

        Step 1: send our IPCP ConfReq (device is IPCP OPT_SILENT).
        Step 2: wait for device's IPCP ConfReq (IP=0.0.0.0, DNS request).
        Step 3: Nak the device's request, supplying peer_ip and dns_ip.
        Step 4: wait for device's re-sent ConfReq with assigned values.
        Step 5: ACK device's ConfReq; wait for device to ACK ours.

        Polls in 4-second windows and retransmits our ConfReq when no IPCP
        activity arrives, so the handshake completes even if the first packet
        is lost.

        Returns True when IPCP reaches OPENED, False on timeout.
        """
        RETRY_INTERVAL = 4.0

        deadline   = time.monotonic() + timeout

        # Step 1: send our ConfReq
        our_id     = self.send_ipcp_confreq(self.our_ip)
        dev_acked  = False   # True once device acks our ConfReq
        we_acked   = False   # True once we've acked device's final ConfReq

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break

            pkt = self.recv_cp(PROTO_IPCP,
                               timeout=min(RETRY_INTERVAL, remaining))

            if pkt is None:
                if not dev_acked and time.monotonic() < deadline:
                    log.debug("negotiate_ipcp: no IPCP activity — retransmit "
                              "ConfReq id=%d", our_id)
                    self.send_ipcp_confreq(ip=self.our_ip, pkt_id=our_id)
                continue

            if pkt.code == CODE_CONFACK and pkt.id == our_id:
                log.debug("IPCP: device acked our ConfReq id=%d", our_id)
                dev_acked = True
                if we_acked:
                    log.info("IPCP: OPENED")
                    return True

            elif pkt.code == CODE_CONFREQ:
                # Inspect device's requested IP address
                dev_opts_by_type = {opt.type: opt for opt in pkt.options}
                dev_ip = "0.0.0.0"
                if IPCP_OPT_ADDR in dev_opts_by_type:
                    dev_ip = opt_ip(dev_opts_by_type[IPCP_OPT_ADDR])

                if dev_ip == "0.0.0.0":
                    # Device asking for address assignment — Nak with our offer
                    log.debug("IPCP: device req IP=0.0.0.0, Nak → %s DNS → %s",
                              self.peer_ip, self.dns_ip)
                    nak_opts: List[Option] = [ipcp_opt_addr(self.peer_ip)]
                    if IPCP_OPT_DNS1 in dev_opts_by_type:
                        nak_opts.append(ipcp_opt_dns1(self.dns_ip))
                    self.send_ipcp_confnak(pkt.id, nak_opts)

                else:
                    # Device is proposing a specific IP — ACK it
                    log.debug("IPCP: device req IP=%s → ACK", dev_ip)
                    self.send_ipcp_confack(pkt.id, pkt.raw_opts)
                    we_acked = True
                    if dev_acked:
                        log.info("IPCP: OPENED")
                        return True

            elif pkt.code == CODE_CONFNAK and pkt.id == our_id:
                # Device Nak'd our ConfReq — accept its suggestion and retry
                opts_by_type = {opt.type: opt for opt in pkt.options}
                new_ip = self.our_ip
                if IPCP_OPT_ADDR in opts_by_type:
                    new_ip = opt_ip(opts_by_type[IPCP_OPT_ADDR])
                log.debug("IPCP: ConfNak on our req, adjusting IP to %s", new_ip)
                our_id = self.send_ipcp_confreq(new_ip)

            elif pkt.code == CODE_CONFREJ and pkt.id == our_id:
                # Device rejected some options — drop them and retry
                our_id = self.send_ipcp_confreq(options=[ipcp_opt_addr(self.our_ip)])

        log.warning("negotiate_ipcp: timed out")
        return False

    def connect(self, lcp_timeout: float = 20.0,
                ipcp_timeout: float = 20.0) -> bool:
        """
        Full LCP + IPCP negotiation.  Returns True if the link reaches RUNNING.
        """
        if not self.negotiate_lcp(timeout=lcp_timeout):
            log.error("connect: LCP negotiation failed")
            return False
        if not self.negotiate_ipcp(timeout=ipcp_timeout):
            log.error("connect: IPCP negotiation failed")
            return False
        return True

    def disconnect(self, timeout: float = 8.0) -> bool:
        """
        Send LCP Terminate-Request and wait for Terminate-Ack.

        Returns True if the device acknowledged within *timeout* seconds.
        """
        tid = self.send_lcp_termreq()
        log.info("disconnect: sent TermReq id=%d", tid)
        ack = self.wait_lcp_termack(timeout)
        if ack:
            log.info("disconnect: received TermAck — link down")
        else:
            log.warning("disconnect: no TermAck within %.1f s", timeout)
        return ack is not None

    # ── Diagnostic helpers ────────────────────────────────────────────────────

    def flush_rx(self, window: float = 0.3) -> List[Tuple[int, bytes]]:
        """
        Drain all frames that arrive within *window* seconds.

        Useful at the start of a test to discard any leftover traffic from
        a previous session.
        """
        flushed = []
        deadline = time.monotonic() + window
        while time.monotonic() < deadline:
            self._pump()
            while self._rx_buf:
                flushed.append(self._rx_buf.pop(0))
            time.sleep(0.01)
        return flushed

    def silence(self, duration: float) -> None:
        """
        Do nothing for *duration* seconds (still draining echo-requests).

        Used by timeout / reconnect tests to simulate a silent host.
        """
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            self._pump()
            time.sleep(0.02)
