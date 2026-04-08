# Nucleo446 Project Map

Last updated: 2026-04-08  
Purpose: Fast orientation for new sessions. Read this before touching any source file.

---

## Hardware

| Item | Detail |
|------|--------|
| Board | STM32F446RE (Nucleo-64) |
| SYSCLK | 84 MHz (HSI 16 MHz → PLL M=16 N=336 P=4) |
| APB2 (USART1) | 84 MHz |
| APB1 | 42 MHz |
| PPP serial | USART1, PA9/PA10, 921600 baud, 8N1, no flow control, DMA2 Stream2 Ch4 RX |
| CLI/debug | USART2, 115200 baud → `print()` / `printers.h` |
| RTOS | Tea cooperative scheduler (NO_SYS=1), `later()` / `in(msec(...), ...)` |

---

## Network

| Item | Value |
|------|-------|
| Board IP | 10.0.0.2 (assigned by pppd via IPCP) |
| Mac PPP end | 10.0.0.1 |
| DNS | 8.8.8.8 (pushed by pppd `ms-dns 8.8.8.8`) |
| SNTP server 0 | 162.159.200.123 (Cloudflare, hardcoded IP — no DNS needed) |
| SNTP server 1 | pool.ntp.org (DNS fallback) |
| SNTP update | every 60 s while debugging (change to 3600000 for production) |

---

## Mac-side setup (must run every session)

```bash
# 1. Enable IP forwarding
sudo sysctl -w net.inet.ip.forwarding=1

# 2. NAT — board's 10.0.0.2 masquerades as Mac's IP on internet traffic
IFACE=$(route -n get 8.8.8.8 | awk '/interface:/{print $2}')
echo "nat on $IFACE inet from 10.0.0.0/24 to any -> ($IFACE) round-robin" | sudo pfctl -ef -

# 3. Start pppd — hold board in reset, run this, wait 5 s, release reset
sudo pppd /dev/tty.usbserial-XXXX 921600 10.0.0.1:10.0.0.2 noauth local nodetach ms-dns 8.8.8.8
```

**Startup sequence**: hold board in reset → run pppd → wait 5 s → release reset.  
pppd drives both LCP and IPCP negotiation (board is passive via `OPT_SILENT`).

**Verify pfctl**: `sudo pfctl -s nat` — should show `nat on <iface> inet from 10.0.0.0/24 ...`  
**Verify forwarding**: `sysctl net.inet.ip.forwarding` — must return `1`

---

## Modified Files

### `Board/ppp_netif.c` — PPP glue, SNTP init, CLI show-ppp
**All changes in this file:**

- Added `#include "lwip/dns.h"`, `#include "lwip/apps/sntp.h"`, `#include "clocks.h"`
- Added `sntp_rtc_set(uint32_t sec)` — SNTP callback; subtracts NTP epoch offset
  (2208988800) and calls `set_utc(unix_sec)`
- Added `show_ppp()` — CLI command printing phase, LCP/IPCP FSM states, IP/DNS
- `ppp_netif_init()` additions:
  - `ppp_set_neg_pcomp(s_ppp, 0)` — disable PFC (macOS compatibility)
  - `ppp_set_neg_accomp(s_ppp, 0)` — disable ACFC (macOS kernel timing fix)
  - `ppp_set_notify_phase_callback(s_ppp, ppp_notify_phase_cb)`
  - `s_ppp->ipcp_fsm.flags |= OPT_SILENT` — board waits for pppd's IPCP ConfReq
  - `s_ppp->lcp_fsm.flags |= OPT_SILENT` — board waits for pppd's LCP ConfReq
  - `ppp_set_usepeerdns(s_ppp, 1)` — request DNS via IPCP option 129
- `ppp_link_status_cb()` on `PPPERR_NONE`: calls `sntp_setoperatingmode()`,
  `sntp_setserver(0, &ntp_ip)`, `sntp_setservername(1, "pool.ntp.org")`, `sntp_init()`
- `ppp_link_status_cb()` on error/close: calls `sntp_stop()`
- `ppp_timer_action()` diagnostic: shows `lcp=` state during ESTABLISH,
  `ipcp=` state during NETWORK+, both with `rtx=` retransmit counter

**Why OPT_SILENT on both FSMs**: macOS kernel PPP driver drops the first frame
after serial port open. Board being passive means pppd always initiates; by the
time pppd sends its ConfReq the kernel driver is ready. Same fix cured both LCP
and IPCP deadlocks.

**rtx=10 is healthy**: means FSM reached OPENED with zero retransmits (counter
starts at maxretransmits=10, decrements each retry).

---

### `Board/ppp_netif.h` — added declarations
- `void show_ppp(void)` — bound to `show-ppp` CLI command
- (sntp_rtc_set is declared via forward decl in lwipopts.h)

---

### `Board/clocks.h` — added one declaration
- `void set_utc(Long utc)` — was missing; defined in `clocks.c`

---

### `Board/nucleowords.txt` — CLI command table
Added to the `Words // system` block:
```
show-ppp    show_ppp    // show PPP link phase, LCP/IPCP FSM states, IP and DNS addresses
```
Regenerate `wordlist.c` / `help.c` via the prebuild `parsewords.py` step after any edit here.

---

### `Core/Src/usart.c` — baud rate
- Line ~89: USART1 `BaudRate = 921600` (was 115200)
- USART2 (CLI) remains at 115200 — do not change

---

### `Middlewares/lwIP/lwipopts.h` — lwIP + SNTP config
Key settings added/changed:
```c
#define LWIP_DNS            1       // DNS resolver (needed for SNTP hostname)
#define SNTP_SET_SYSTEM_TIME(sec)   sntp_rtc_set(sec)
#define SNTP_SERVER_DNS     1       // allow sntp_setservername()
#define SNTP_UPDATE_DELAY   60000   // 60 s while debugging; use 3600000 in production
#define SNTP_STARTUP_DELAY  0       // send first request immediately (no random jitter)
```
Also contains forward decl: `void sntp_rtc_set(uint32_t sec);`

---

### `CMakeLists.txt` — build: added SNTP source
```cmake
set(LWIP_SNTP_SRC "${lwip_SOURCE_DIR}/src/apps/sntp/sntp.c")
# added to add_library(lwip_ppp OBJECT ...):
${LWIP_SNTP_SRC}
```
dns.c is already covered by `file(GLOB LWIP_CORE_SRC ... src/core/*.c)` — do not add it again.

---

## Read-only files (do not need re-reading)

| File | What it does |
|------|-------------|
| `Board/clocks.c` | `set_utc(Long utc)` — converts Unix timestamp via gmtime(), writes STM32 RTC via LL_RTC_TIME_Config / LL_RTC_DATE_Config; also writes backup reg 0 = 0x32F2 so MX_RTC_Init skips re-init on reboot |
| `Board/ppp_transport_usart1.c` | USART1 byte queues + DMA RX + TX interrupt; calls `ppp_netif_feed()` |
| `Board/nucleo_cli.c` | `show_sys()`, `show_timers()`, `do_reboot()` — pattern reference for CLI functions |
| `Middlewares/lwIP/arch/sys_arch.c` | `sys_now()` → `get_ticks()` in ms; `LWIP_RAND()` → `lwip_rand32()` |
| `Middlewares/Third_Party/lwIP/src/apps/sntp/sntp.c` | Reference copy only — **build uses FetchContent lwIP** from GitHub (`${lwip_SOURCE_DIR}`) |

---

## Status: SNTP + RTC — WORKING ✓

SNTP syncs successfully on link-up. UTC time is set in the STM32 RTC via `set_utc()`.
Packets confirmed visible in tcpdump on `ppp0`.

**Resolution path**:
- Root cause of no-send: `SNTP_STARTUP_DELAY` defaulted to 1 (random 0–5 s jitter).
  Fixed with `#define SNTP_STARTUP_DELAY 0` in lwipopts.h → first request fires immediately.
- NTP→Unix epoch offset (2208988800) was removed from `sntp_rtc_set()` — `set_utc()`
  handles the epoch conversion internally, so pass `sec` directly.
- NAT and IP forwarding confirmed required on Mac each session (see setup above).
- tcpdump on `ppp0` works; must start tcpdump **after** pppd but **before** releasing
  board from reset to catch the full negotiation + SNTP exchange.

**Current `sntp_rtc_set()`** (ppp_netif.c):
```c
void sntp_rtc_set(uint32_t sec) {
    print("[SNTP] sync utc="); printDec(sec); printCr();
    set_utc((Long)sec);
}
```

---

## CLI commands on board (USART2 terminal)

| Command | Function | Notes |
|---------|----------|-------|
| `show-ppp` | `show_ppp()` | phase, LCP/IPCP state, IP, peer, DNS |
| `show-sys` | `show_sys()` | clock frequencies, uptime |
| `show-time` | `show_timer()` | delta timer state |
| `show-timers` | `show_timers()` | all TIM1-14 + RTC |
| `reboot` | `do_reboot()` | NVIC_SystemReset() |
| `pins` | `gpio_dump_all()` | all GPIO states |

---

## PPP FSM state reference (RFC 1661)

| # | Name | Meaning |
|---|------|---------|
| 0 | INITIAL | layer down, not open |
| 1 | STARTING | layer down, open requested |
| 2 | CLOSED | layer up, not open |
| 3 | STOPPED | passive — waiting for peer (OPT_SILENT) |
| 4 | CLOSING | |
| 5 | STOPPING | |
| 6 | REQSENT | ConfReq sent, awaiting reply |
| 7 | ACKRCVD | |
| 8 | ACKSENT | |
| 9 | OPENED | negotiation complete |

**PPP phases**: DEAD → INIT → ESTABLISH (LCP) → NETWORK (IPCP) → RUNNING
