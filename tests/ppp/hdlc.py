"""
hdlc.py — HDLC framing layer for PPPoS (RFC 1662).

Handles:
  - FCS-16 (CCITT CRC-16, bit-reversed generator 0x8408)
  - Byte stuffing with configurable ACCM (async control-char map)
  - Frame delimiting with 0x7E flag bytes
  - Serial byte-stream → frame extraction via HDLCFramer

Frame wire format (PPPoS, ACFC/PFC disabled):
    7E  FF 03  PP PP  [payload]  FCS_LO FCS_HI  7E
        ^addr  ^ctrl  ^protocol  ^FCS (little-endian, 16-bit)

FCS covers: addr + ctrl + protocol + payload  (all before byte-stuffing).

Byte stuffing:
    0x7E  →  7D 5E        (always)
    0x7D  →  7D 5D        (always)
    0x00–0x1F  →  7D (b^0x20)  if bit b is set in the sender's ACCM
"""

from __future__ import annotations

import struct
from typing import Optional, Tuple

# ── FCS-16 ────────────────────────────────────────────────────────────────────
# Generator polynomial 0x8408 = bit-reverse of CCITT 0x1021
# Initial value 0xFFFF, XOR-out 0xFFFF, good-frame residue 0xF0B8.

def _build_fcs16_table() -> list:
    table = []
    for b in range(256):
        v = b
        for _ in range(8):
            v = (v >> 1) ^ 0x8408 if (v & 1) else (v >> 1)
        table.append(v)
    return table

_FCS16_TABLE: list = _build_fcs16_table()
FCS16_INIT:   int  = 0xFFFF
FCS16_GOOD:   int  = 0xF0B8   # expected residue after feeding payload + 2 FCS bytes


def fcs16(data: bytes, init: int = FCS16_INIT) -> int:
    """Compute FCS-16 over *data* starting from *init*."""
    fcs = init
    for b in data:
        fcs = (fcs >> 8) ^ _FCS16_TABLE[(fcs ^ b) & 0xFF]
    return fcs


def fcs16_valid(data: bytes) -> bool:
    """Return True when *data* ends with its correct FCS (good-residue check)."""
    return fcs16(data) == FCS16_GOOD


# ── Byte stuffing ─────────────────────────────────────────────────────────────

FLAG:         int = 0x7E   # HDLC frame delimiter
ESCAPE:       int = 0x7D   # HDLC escape byte
ESCAPE_XOR:   int = 0x20   # XOR mask applied to escaped byte

# Default ACCM: bit N set → byte N (0x00–0x1F) must be escaped on TX.
# 0xFFFFFFFF means escape all 32 control characters.
ACCM_DEFAULT: int = 0xFFFFFFFF
ACCM_NONE:    int = 0x00000000


def _must_escape(byte: int, accm: int) -> bool:
    if byte == FLAG or byte == ESCAPE:
        return True
    if byte < 0x20 and ((accm >> byte) & 1):
        return True
    return False


def stuff(data: bytes, accm: int = ACCM_DEFAULT) -> bytes:
    """Apply HDLC byte stuffing to *data* using *accm* for control characters."""
    out = bytearray()
    for b in data:
        if _must_escape(b, accm):
            out.append(ESCAPE)
            out.append(b ^ ESCAPE_XOR)
        else:
            out.append(b)
    return bytes(out)


def unstuff(data: bytes) -> bytes:
    """Remove HDLC byte stuffing.  No flag bytes expected in *data*."""
    out = bytearray()
    escaped = False
    for b in data:
        if escaped:
            out.append(b ^ ESCAPE_XOR)
            escaped = False
        elif b == ESCAPE:
            escaped = True
        else:
            out.append(b)
    return bytes(out)


# ── Frame encode / decode ─────────────────────────────────────────────────────

ADDR:  int = 0xFF
CTRL:  int = 0x03


def encode_frame(protocol: int, payload: bytes,
                 accm: int = ACCM_DEFAULT) -> bytes:
    """
    Build a complete HDLC/PPPoS frame.

    Returns: FLAG + stuffed(addr ctrl proto payload FCS) + FLAG

    *accm* controls which control characters are escaped on transmit.
    Use ACCM_DEFAULT (safe) until both sides negotiate a smaller map.
    """
    addr_ctrl = bytes([ADDR, CTRL])
    proto     = struct.pack('!H', protocol)
    inner     = addr_ctrl + proto + payload

    raw_fcs   = fcs16(inner) ^ 0xFFFF          # final XOR
    frame_buf = inner + struct.pack('<H', raw_fcs)   # FCS little-endian

    return bytes([FLAG]) + stuff(frame_buf, accm) + bytes([FLAG])


def decode_frame(raw: bytes) -> Optional[Tuple[int, bytes]]:
    """
    Decode a raw HDLC frame (flag bytes optional).

    Returns (protocol, payload) on success, or None if the FCS is bad
    or the frame is too short to be valid.
    """
    # Strip leading/trailing flag bytes.
    data = raw.strip(bytes([FLAG]))
    if not data:
        return None

    inner = unstuff(data)

    # Minimum: addr(1) + ctrl(1) + proto(2) + fcs(2) = 6 bytes
    if len(inner) < 6:
        return None

    if not fcs16_valid(inner):
        return None

    # Skip address + control (always 0xFF 0x03 when ACFC is off)
    offset = 0
    if len(inner) >= 2 and inner[0] == ADDR and inner[1] == CTRL:
        offset = 2

    # Ensure there is room for the 2-byte protocol field and 2-byte FCS
    if offset + 4 > len(inner):
        return None

    protocol = struct.unpack('!H', inner[offset:offset + 2])[0]
    payload  = inner[offset + 2: len(inner) - 2]   # strip the 2 FCS bytes

    return protocol, payload


# ── HDLCFramer — stateful byte-stream decoder ─────────────────────────────────

class HDLCFramer:
    """
    Feed raw serial bytes; collect complete decoded PPP frames.

    Usage::

        framer = HDLCFramer()
        framer.push(chunk_from_serial)
        for protocol, payload in framer.drain():
            handle(protocol, payload)
    """

    # Maximum bytes to accumulate before discarding — guards against an
    # endless run of non-FLAG bytes (e.g. a stuck TX line).
    _MAX_BUF = 4096

    def __init__(self) -> None:
        self._buf:   bytearray               = bytearray()
        self._ready: list[Tuple[int, bytes]] = []

    def push(self, data: bytes) -> None:
        """Feed a chunk of raw bytes from the serial port.

        The framer starts collecting bytes immediately without requiring a
        leading FLAG (RFC 1662 §4.2 allows the opening flag to be omitted).
        A FLAG byte always attempts to decode whatever has accumulated, then
        clears the buffer and stays ready for the next frame.  FCS checking
        in decode_frame() silently discards any garbage that crept in before
        the first valid frame.
        """
        for b in data:
            if b == FLAG:
                if self._buf:
                    result = decode_frame(bytes(self._buf))
                    if result is not None:
                        self._ready.append(result)
                    self._buf.clear()
                # Stay ready to collect — no _in_frame gating needed.
            else:
                self._buf.append(b)
                # Prevent unbounded growth if FLAGS never arrive.
                if len(self._buf) > self._MAX_BUF:
                    self._buf.clear()

    def drain(self) -> list[Tuple[int, bytes]]:
        """Return and clear all complete frames received so far."""
        frames = list(self._ready)
        self._ready.clear()
        return frames

    def pending(self) -> int:
        """Number of complete frames waiting to be drained."""
        return len(self._ready)
