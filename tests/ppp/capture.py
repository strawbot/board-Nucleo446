#!/usr/bin/env python3
"""
capture.py — PPPoS frame capture and decode tool.

Connects to a serial port and pretty-prints every PPP frame in real time.
Useful for characterising what a real host (pppd, macOS, Windows RAS) sends
before writing test cases, and for observing the embedded device's actual
behaviour.

Usage::

    python capture.py /dev/tty.usbserial-XXX [baud]
    python capture.py COM3 115200

Output format::

    HH:MM:SS.mmm  RX  LCP ConfReq id=1 [MRU=1500, Magic=0x12345678]
    HH:MM:SS.mmm  RX  LCP ConfAck id=1 [MRU=1500, Magic=0x12345678]
    HH:MM:SS.mmm  RX  IPCP ConfReq id=3 [Addr=0.0.0.0, DNS1=0.0.0.0]
    ...

Press Ctrl-C to stop.  Frames are also saved to a timestamped .pcap-style
text log if --save is given.

Because ACFC/PFC are disabled on the device, every frame carries the full
0xFF 0x03 address/control prefix and a 2-byte protocol field — this tool
assumes that and does not attempt to parse compressed headers.
"""

from __future__ import annotations

import argparse
import datetime
import sys
import time

import serial

from hdlc import HDLCFramer
from ppp_proto import (
    PROTO_LCP, PROTO_IPCP, PROTO_IP,
    format_cp_frame, parse_cp_packet, decode_options,
)

# ── Protocol name ─────────────────────────────────────────────────────────────

def _proto_name(proto: int) -> str:
    return {PROTO_LCP: "LCP", PROTO_IPCP: "IPCP",
            PROTO_IP: "IP"}.get(proto, f"0x{proto:04X}")


def _format_frame(proto: int, payload: bytes) -> str:
    if proto in (PROTO_LCP, PROTO_IPCP):
        return format_cp_frame(proto, payload)
    if proto == PROTO_IP:
        return f"IP  {len(payload)} bytes"
    return f"{_proto_name(proto)}  {payload.hex()}"


# ── Capture loop ──────────────────────────────────────────────────────────────

def run_capture(port: str, baud: int, save_path: str | None) -> None:
    log_file = None
    if save_path:
        log_file = open(save_path, 'w')
        print(f"  Saving to {save_path}")

    framer = HDLCFramer()
    frame_count = 0

    try:
        with serial.Serial(port, baud,
                           bytesize=serial.EIGHTBITS,
                           parity=serial.PARITY_NONE,
                           stopbits=serial.STOPBITS_ONE,
                           timeout=0.05) as ser:
            print(f"  Capturing on {port} @ {baud} baud.  Press Ctrl-C to stop.\n")

            while True:
                chunk = ser.read(256)
                if chunk:
                    framer.push(chunk)

                for proto, payload in framer.drain():
                    ts   = datetime.datetime.now().strftime('%H:%M:%S.%f')[:12]
                    desc = _format_frame(proto, payload)
                    line = f"{ts}  RX  {desc}"
                    print(line)
                    if log_file:
                        log_file.write(line + '\n')
                        log_file.flush()
                    frame_count += 1

                time.sleep(0.002)

    except KeyboardInterrupt:
        print(f"\n  Captured {frame_count} frames.")
    finally:
        if log_file:
            log_file.close()


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="PPPoS frame capture and decode tool"
    )
    parser.add_argument("port",
                        help="Serial port (e.g. /dev/tty.usbserial-XXX or COM3)")
    parser.add_argument("baud", nargs='?', type=int, default=921600,
                        help="Baud rate (default: 921600)")
    parser.add_argument("--save", metavar="FILE",
                        help="Save decoded frames to FILE")
    args = parser.parse_args()

    run_capture(args.port, args.baud, args.save)


if __name__ == "__main__":
    main()
