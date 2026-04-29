#!/usr/bin/env python3
"""
test_lcp_quick.py — End-to-end LCP connectivity smoke test.

Run from the tests/ppp directory with PPP_PORT set:

    PPP_PORT=/dev/tty.usbserial-XXX python3 test_lcp_quick.py

Frame-level DEBUG logs go to stdout so you can see the exact exchange.
"""

from __future__ import annotations

import logging
import os
import sys

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s.%(msecs)03d  %(levelname)-5s  %(message)s",
    datefmt="%H:%M:%S",
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ppp_peer import PPPPeer

PORT = os.environ.get("PPP_PORT")
BAUD = int(os.environ.get("PPP_BAUD", "921600"))

if PORT is None:
    print("ERROR: PPP_PORT not set.")
    print("  export PPP_PORT=/dev/tty.usbserial-XXX")
    print("  then re-run: python3 test_lcp_quick.py")
    sys.exit(1)

print(f"\nOpening {PORT} @ {BAUD} baud")

with PPPPeer(PORT, baud=BAUD) as p:

    print("\n─── flush stale RX ───")
    stale = p.flush_rx(window=0.5)
    print(f"    flushed {len(stale)} stale frame(s)\n")

    print("─── LCP negotiation ───")
    ok = p.negotiate_lcp(timeout=20.0)

    print()
    if ok:
        print("LCP: OPENED ✓ — both sides reached OPENED state")
        print()
        print("─── disconnect ───")
        p.disconnect(timeout=5.0)
    else:
        print("LCP: FAILED ✗ — timed out before reaching OPENED")
        print("     Check USART2 CLI: run 'show-ppp' to see device FSM state")

    print()
