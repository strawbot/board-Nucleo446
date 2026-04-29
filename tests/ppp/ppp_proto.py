"""
ppp_proto.py — PPP protocol constants and LCP/IPCP packet codec.

Covers:
  - PPP protocol numbers (LCP, IPCP, IP)
  - RFC 1661 CP (Control Protocol) code values
  - LCP option types and encode/decode (RFC 1661 / 1662)
  - IPCP option types and encode/decode (RFC 1332 / 1877)
  - build_cp_packet() / parse_cp_packet() for all code types
  - Pretty-print helpers for diagnostics

The device under test (STM32F446 + lwIP PPPoS) has these constraints:
  - ACFC and PFC disabled: frames always carry 0xFF 0x03 addr/ctrl and
    2-byte protocol field.
  - No authentication (PAP/CHAP disabled).
  - No VJ compression.
  - LCP OPT_SILENT: device never sends the first ConfReq; the peer must.
  - IPCP OPT_SILENT: same — peer sends the first IPCP ConfReq.
  - Device requests peer DNS via IPCP option 129 (ms-dns).
  - LCP echo interval 5 s, 3 failures → peer-dead.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ── PPP protocol numbers ──────────────────────────────────────────────────────

PROTO_IP:    int = 0x0021
PROTO_IPCP:  int = 0x8021
PROTO_LCP:   int = 0xC021

# ── RFC 1661 CP code values ───────────────────────────────────────────────────

CODE_CONFREQ: int = 1   # Configure-Request
CODE_CONFACK: int = 2   # Configure-Ack
CODE_CONFNAK: int = 3   # Configure-Nak
CODE_CONFREJ: int = 4   # Configure-Reject
CODE_TERMREQ: int = 5   # Terminate-Request
CODE_TERMACK: int = 6   # Terminate-Ack
CODE_CODEREJ: int = 7   # Code-Reject
CODE_ECHOREQ: int = 9   # Echo-Request  (LCP only)  RFC 1661 §5.8
CODE_ECHOREP: int = 10  # Echo-Reply    (LCP only)  RFC 1661 §5.8
CODE_DISCREQ: int = 11  # Discard-Request (LCP only) RFC 1661 §5.9

_CODE_NAMES: Dict[int, str] = {
    1: "ConfReq", 2: "ConfAck", 3: "ConfNak", 4: "ConfRej",
    5: "TermReq", 6: "TermAck", 7: "CodeRej",
    9: "EchoReq", 10: "EchoRep", 11: "DiscReq",
}

def code_name(code: int) -> str:
    return _CODE_NAMES.get(code, f"Code({code})")


# ── LCP option types (RFC 1661, RFC 1662) ─────────────────────────────────────

LCP_OPT_MRU:    int = 0x01   # Maximum Receive Unit, 2-byte value
LCP_OPT_ACCM:   int = 0x02   # Async Control Char Map, 4-byte value
LCP_OPT_AUTH:   int = 0x03   # Authentication Protocol
LCP_OPT_MAGIC:  int = 0x05   # Magic Number, 4-byte value
LCP_OPT_PFC:    int = 0x07   # Protocol Field Compression (no value)
LCP_OPT_ACFC:   int = 0x08   # Addr/Ctrl Field Compression (no value)

_LCP_OPT_NAMES: Dict[int, str] = {
    0x01: "MRU", 0x02: "ACCM", 0x03: "Auth",
    0x05: "Magic", 0x07: "PFC", 0x08: "ACFC",
}

# ── IPCP option types (RFC 1332, RFC 1877) ────────────────────────────────────

IPCP_OPT_COMPRESS: int = 0x02   # IP Compression Protocol
IPCP_OPT_ADDR:     int = 0x03   # IP Address (4-byte)
IPCP_OPT_DNS1:     int = 0x81   # Primary DNS Server Address (RFC 1877)
IPCP_OPT_NBNS1:    int = 0x82   # Primary NBNS Server Address
IPCP_OPT_DNS2:     int = 0x83   # Secondary DNS Server Address
IPCP_OPT_NBNS2:    int = 0x84   # Secondary NBNS Server Address

_IPCP_OPT_NAMES: Dict[int, str] = {
    0x02: "Compress", 0x03: "Addr",
    0x81: "DNS1", 0x82: "NBNS1", 0x83: "DNS2", 0x84: "NBNS2",
}

# ── Generic TLV option ────────────────────────────────────────────────────────

@dataclass
class Option:
    """A single TLV option as carried in ConfReq / ConfAck / ConfNak / ConfRej."""
    type:  int
    value: bytes = field(default_factory=bytes)

    @property
    def length(self) -> int:
        """Wire length = 2 (type + length bytes) + len(value)."""
        return 2 + len(self.value)


def encode_options(options: List[Option]) -> bytes:
    """Serialise a list of Options into a byte string."""
    out = bytearray()
    for opt in options:
        out.append(opt.type)
        out.append(opt.length)
        out.extend(opt.value)
    return bytes(out)


def decode_options(data: bytes) -> List[Option]:
    """
    Parse a byte string into a list of Options.

    Unknown option types are preserved as-is so they can be re-encoded
    verbatim (needed for ConfAck, which must echo all options unchanged).
    """
    opts: List[Option] = []
    i = 0
    while i + 1 < len(data):
        opt_type = data[i]
        opt_len  = data[i + 1]
        if opt_len < 2:
            break                          # malformed — stop parsing
        value = data[i + 2: i + opt_len]
        opts.append(Option(opt_type, bytes(value)))
        i += opt_len
    return opts


# ── Typed option constructors ─────────────────────────────────────────────────

def lcp_opt_mru(mru: int = 1500) -> Option:
    return Option(LCP_OPT_MRU, struct.pack('!H', mru))

def lcp_opt_accm(accm: int = 0x00000000) -> Option:
    return Option(LCP_OPT_ACCM, struct.pack('!I', accm))

def lcp_opt_magic(magic: Optional[int] = None) -> Option:
    if magic is None:
        magic = int.from_bytes(os.urandom(4), 'big')
    return Option(LCP_OPT_MAGIC, struct.pack('!I', magic))

def lcp_opt_pfc() -> Option:
    return Option(LCP_OPT_PFC, b'')

def lcp_opt_acfc() -> Option:
    return Option(LCP_OPT_ACFC, b'')

def ipcp_opt_addr(ip: str) -> Option:
    return Option(IPCP_OPT_ADDR, _ip_to_bytes(ip))

def ipcp_opt_dns1(ip: str) -> Option:
    return Option(IPCP_OPT_DNS1, _ip_to_bytes(ip))

def ipcp_opt_dns2(ip: str) -> Option:
    return Option(IPCP_OPT_DNS2, _ip_to_bytes(ip))

def _ip_to_bytes(ip: str) -> bytes:
    parts = [int(x) for x in ip.split('.')]
    return bytes(parts)

def _bytes_to_ip(b: bytes) -> str:
    return '.'.join(str(x) for x in b)


# ── Option value extractors ───────────────────────────────────────────────────

def opt_magic(opt: Option) -> int:
    """Extract magic number from an LCP_OPT_MAGIC option."""
    return struct.unpack('!I', opt.value)[0]

def opt_mru(opt: Option) -> int:
    """Extract MRU from an LCP_OPT_MRU option."""
    return struct.unpack('!H', opt.value)[0]

def opt_accm(opt: Option) -> int:
    """Extract ACCM from an LCP_OPT_ACCM option."""
    return struct.unpack('!I', opt.value)[0]

def opt_ip(opt: Option) -> str:
    """Extract dotted-decimal IP string from an IPCP address option."""
    return _bytes_to_ip(opt.value)


# ── CP packet build / parse ───────────────────────────────────────────────────

def build_cp_packet(code: int, pkt_id: int, data: bytes = b'') -> bytes:
    """
    Build a Control Protocol packet (LCP or IPCP payload).

    Format: Code(1) | ID(1) | Length(2) | Data(...)
    Length includes the 4-byte header.
    """
    length = 4 + len(data)
    return struct.pack('!BBH', code, pkt_id, length) + data


def parse_cp_packet(payload: bytes) -> Optional[Tuple[int, int, bytes]]:
    """
    Parse a Control Protocol packet.

    Returns (code, id, data) or None if the payload is too short.
    """
    if len(payload) < 4:
        return None
    code, pkt_id, length = struct.unpack('!BBH', payload[:4])
    # Clip to declared length (guards against trailing garbage)
    data = payload[4:length]
    return code, pkt_id, data


# ── Echo-Request / Echo-Reply data ────────────────────────────────────────────

def build_echo_data(magic: int, extra: bytes = b'') -> bytes:
    """Build the data field for LCP Echo-Request / Echo-Reply."""
    return struct.pack('!I', magic) + extra

def parse_echo_magic(data: bytes) -> int:
    """Extract the magic number from Echo-Request / Echo-Reply data."""
    if len(data) < 4:
        return 0
    return struct.unpack('!I', data[:4])[0]


# ── Pretty-print helpers ──────────────────────────────────────────────────────

def _proto_name(proto: int) -> str:
    return {PROTO_LCP: "LCP", PROTO_IPCP: "IPCP", PROTO_IP: "IP"}.get(
        proto, f"0x{proto:04X}"
    )

def _opt_name(proto: int, opt_type: int) -> str:
    if proto == PROTO_LCP:
        return _LCP_OPT_NAMES.get(opt_type, f"Opt({opt_type})")
    if proto == PROTO_IPCP:
        return _IPCP_OPT_NAMES.get(opt_type, f"Opt(0x{opt_type:02X})")
    return f"Opt({opt_type})"

def _opt_value_str(proto: int, opt: Option) -> str:
    try:
        if proto == PROTO_LCP:
            if opt.type == LCP_OPT_MRU:
                return str(opt_mru(opt))
            if opt.type == LCP_OPT_ACCM:
                return f"0x{opt_accm(opt):08X}"
            if opt.type == LCP_OPT_MAGIC:
                return f"0x{opt_magic(opt):08X}"
        if proto in (PROTO_LCP, PROTO_IPCP):
            if opt.type in (IPCP_OPT_ADDR, IPCP_OPT_DNS1, IPCP_OPT_DNS2,
                            IPCP_OPT_NBNS1, IPCP_OPT_NBNS2):
                return opt_ip(opt)
    except Exception:
        pass
    return opt.value.hex()


def format_cp_frame(proto: int, payload: bytes) -> str:
    """Return a human-readable one-line description of a CP frame."""
    parsed = parse_cp_packet(payload)
    if parsed is None:
        return f"{_proto_name(proto)} <unparseable>"

    code, pkt_id, data = parsed
    cname = code_name(code)
    pname = _proto_name(proto)

    if code in (CODE_CONFREQ, CODE_CONFACK, CODE_CONFNAK, CODE_CONFREJ):
        opts = decode_options(data)
        opt_strs = []
        for opt in opts:
            name = _opt_name(proto, opt.type)
            val  = _opt_value_str(proto, opt)
            opt_strs.append(f"{name}={val}" if val else name)
        return f"{pname} {cname} id={pkt_id} [{', '.join(opt_strs)}]"

    if code in (CODE_ECHOREQ, CODE_ECHOREP):
        magic = parse_echo_magic(data)
        return f"{pname} {cname} id={pkt_id} magic=0x{magic:08X}"

    if code in (CODE_TERMREQ, CODE_TERMACK):
        return f"{pname} {cname} id={pkt_id}"

    return f"{pname} {cname} id={pkt_id} data={data.hex()}"
