/**
 * @file  lwipopts.h
 * @brief lwIP configuration for STM32F446 + PPPoS over USART1.
 *
 * Runs in NO_SYS=1 (bare-metal cooperative) mode, matched to the tea
 * event scheduler.  sys_check_timeouts() is called from ppp_netif_poll()
 * on every main-loop iteration.
 *
 * Memory budget (STM32F446 has 128 KB SRAM):
 *   lwIP heap          8 KB
 *   pbuf pool          8 × 512 B = 4 KB
 *   PPP RX buffer      ~1.5 KB (in pppos state)
 *   USART1 TX queue    2 KB  (in ppp_transport_usart1.c)
 *   USART1 RX queue    512 B (in ppp_transport_usart1.c)
 *   Total:            ~16 KB
 */

#include <stdint.h>

#ifndef LWIPOPTS_H
#define LWIPOPTS_H

/* ── errno ───────────────────────────────────────────────────────────────── */
/* src/include/lwip is on the -I path, so <errno.h> resolves to lwip/errno.h
 * before newlib's header.  Tell lwIP to own errno rather than chain out.    */
#define LWIP_PROVIDE_ERRNO          1

/* ── Operating mode ─────────────────────────────────────────────────────── */
#define NO_SYS                      1   /* bare-metal, no RTOS              */
#define LWIP_TIMERS                 1   /* needed for PPP retransmit timers */
#define LWIP_TIMERS_CUSTOM          0

/* ── PPP / serial support ───────────────────────────────────────────────── */
#define PPP_SUPPORT                 1   /* enable PPP                       */
#define PPPOS_SUPPORT               1   /* serial (async) PPP               */
#define PPPOE_SUPPORT               0
#define PPPOL2TP_SUPPORT            0
#define PPP_NOTIFY_PHASE            1   /* phase-change callbacks           */

/* Authentication — peer is pppd with "noauth"; disable to keep it simple.
 * Enable PAP_SUPPORT or CHAP_SUPPORT here if the peer demands it.         */
#define PAP_SUPPORT                 0
#define CHAP_SUPPORT                0
#define MSCHAP_SUPPORT              0
#define EAP_SUPPORT                 0

/* Van Jacobson TCP/IP header compression */
#define VJ_SUPPORT                  0

/* ── IP ─────────────────────────────────────────────────────────────────── */
#define LWIP_IPV4                   1
#define LWIP_IPV6                   0
#define LWIP_ARP                    0   /* PPP is point-to-point — no ARP    */
#define LWIP_DNS                    1   /* needed for SNTP hostname lookup    */

/* ── Memory ─────────────────────────────────────────────────────────────── */
#define MEM_LIBC_MALLOC             0
#define MEM_ALIGNMENT               4
#define MEM_SIZE                    (8 * 1024)  /* 8 KB heap                */

#define MEMP_NUM_PBUF               16
#define PBUF_POOL_SIZE              8
#define PBUF_POOL_BUFSIZE           512
#define MEMP_NUM_SYS_TIMEOUT        (LWIP_NUM_SYS_TIMEOUT_INTERNAL + 2)

/* ── Protocols ──────────────────────────────────────────────────────────── */
#define LWIP_TCP                    1
#define LWIP_UDP                    1
#define LWIP_ICMP                   1   /* allows ping testing              */
#define LWIP_RAW                    0
#define LWIP_DHCP                   0   /* PPP uses negotiated addresses    */
#define LWIP_AUTOIP                 0
#define LWIP_IGMP                   0

/* ── TCP tuning ─────────────────────────────────────────────────────────── */
#define TCP_MSS                     1460
#define TCP_WND                     (2 * TCP_MSS)
#define TCP_SND_BUF                 (2 * TCP_MSS)
#define TCP_SND_QUEUELEN            ((4 * TCP_SND_BUF) / TCP_MSS)

/* ── NO_SYS: disable socket / netconn APIs ──────────────────────────────── */
#define LWIP_SOCKET                 0
#define LWIP_NETCONN                0
#define LWIP_NETIF_API              0

/* ── Loopback ───────────────────────────────────────────────────────────── */
#define LWIP_NETIF_LOOPBACK         0
#define LWIP_HAVE_LOOPIF            0

/* ── Stats — disable to save RAM ───────────────────────────────────────── */
#define LWIP_STATS                  0
#define LWIP_STATS_DISPLAY          0

/* ── Checksums — all in software ───────────────────────────────────────── */
#define CHECKSUM_GEN_IP             1
#define CHECKSUM_GEN_UDP            1
#define CHECKSUM_GEN_TCP            1
#define CHECKSUM_CHECK_IP           1
#define CHECKSUM_CHECK_UDP          1
#define CHECKSUM_CHECK_TCP          1
#define CHECKSUM_GEN_ICMP           1

/* ── SNTP ───────────────────────────────────────────────────────────────── */
/* sntp_rtc_set() is defined in ppp_netif.c; it calls set_utc() in clocks.c */
void sntp_rtc_set(uint32_t sec);
#define SNTP_SET_SYSTEM_TIME(sec)   sntp_rtc_set(sec)
#define SNTP_SERVER_DNS             1   /* allow hostname "pool.ntp.org"      */
#define SNTP_UPDATE_DELAY           3600000  /* re-sync every hour (ms)       */
#define SNTP_STARTUP_DELAY          0        /* send first request immediately, no random delay  */
#define SNTP_MAX_SERVERS            2   /* slot 0 = hardcoded IP, slot 1 = DNS */

/* ── Debug (set LWIP_DEBUG 1 and individual *_DEBUG to enable) ──────────── */
/* Do NOT define LWIP_DEBUG here when debug is off.  Defining it (even to 0)
 * causes defined(LWIP_DEBUG) to be true, which triggers compilation of
 * debug-only static helper functions that are never called — producing
 * -Wunused-function warnings.  lwIP's opt.h already defaults LWIP_DEBUG to
 * 0 via #ifndef, so omitting the definition here is correct and clean.    */
#define PPP_DEBUG                   LWIP_DBG_OFF
#define IP_DEBUG                    LWIP_DBG_OFF
#define TCP_DEBUG                   LWIP_DBG_OFF

#endif /* LWIPOPTS_H */
