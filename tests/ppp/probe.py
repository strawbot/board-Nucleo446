#!/usr/bin/env python3
"""
probe.py — Raw serial probe for PPP bring-up diagnostics.

Sends one LCP ConfReq then listens for 15 seconds, printing each read()
call separately with a millisecond timestamp so you can see exactly when
bytes arrive and whether retransmits appear at the expected 3-second interval.

Usage:
    python3 probe.py /dev/tty.usbserial-XXX
    python3 probe.py /dev/tty.usbserial-XXX 921600
"""

import sys
import time
import serial
from hdlc import HDLCFramer, encode_frame
from ppp_proto import PROTO_LCP, build_cp_packet, encode_options, CODE_CONFREQ
from ppp_proto import lcp_opt_mru, lcp_opt_magic, format_cp_frame

PORT   = sys.argv[1] if len(sys.argv) > 1 else None
BAUD   = int(sys.argv[2]) if len(sys.argv) > 2 else 921600
LISTEN = 15.0   # seconds — long enough for several 3-second retransmits

if PORT is None:
    print("Usage: python3 probe.py /dev/tty.usbserial-XXX [baud]")
    sys.exit(1)

# Build one LCP ConfReq
opts    = [lcp_opt_mru(1500), lcp_opt_magic(0xCAFEBABE)]
payload = build_cp_packet(CODE_CONFREQ, 1, encode_options(opts))
frame   = encode_frame(PROTO_LCP, payload)

print(f"\nProbing {PORT} @ {BAUD} baud")
print(f"TX frame ({len(frame)} bytes): {frame.hex()}\n")

framer      = HDLCFramer()
total_bytes = 0
frame_count = 0
t0          = time.monotonic()

def ms():
    return int((time.monotonic() - t0) * 1000)

with serial.Serial(PORT, BAUD, timeout=0.05) as ser:
    ser.write(frame)
    print(f"[{ms():6d} ms]  TX sent\n")

    deadline = time.monotonic() + LISTEN
    while time.monotonic() < deadline:
        chunk = ser.read(256)
        if chunk:
            stamp = ms()
            total_bytes += len(chunk)
            framer.push(chunk)
            decoded = framer.drain()
            hex_str = " ".join(f"{b:02X}" for b in chunk)
            print(f"[{stamp:6d} ms]  {len(chunk):3d} bytes: {hex_str}")
            for proto, pkt in decoded:
                frame_count += 1
                print(f"           → DECODED: {format_cp_frame(proto, pkt)}")
            print()

print("─" * 60)
print(f"Total bytes received : {total_bytes}")
print(f"Valid frames decoded : {frame_count}")
print()
if total_bytes == 0:
    print("RESULT: No bytes received.")
    print("        Check: is the device running? correct port? baud rate?")
elif frame_count == 0:
    print("RESULT: Bytes received but no valid HDLC frames decoded.")
    print("        Check: baud rate match, FCS, byte stuffing.")
else:
    print(f"RESULT: {frame_count} frame(s) decoded.")
    if total_bytes > 50:
        print("        Multiple frames detected — retransmit path is working.")
    else:
        print("        Only one frame received.")
        print("        Check USART2 CLI: run 'show-ppp' to see LCP FSM state.")
        print("        Expected: lcp=8 (ACKSENT) if ConfReq was sent but missed.")
        print("                  lcp=3 (STOPPED) if ConfReq was never sent.")
