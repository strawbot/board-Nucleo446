/**
 * @file  ppp_netif.c
 * @brief lwIP PPPoS network interface glue for STM32F446 / USART1.
 *
 * This file owns the PPP PCB, the lwIP netif, and all PPP callbacks.
 * The serial transport (byte queues + USART1 interrupts) lives in
 * ppp_transport_usart1.c; this file only handles the protocol layer.
 *
 * ── Startup sequence ─────────────────────────────────────────────────────
 *   1. MX_USART1_UART_Init()       — configure USART1 + NVIC
 *   2. ppp_usart1_transport_init() — enable RXNE interrupt
 *   3. ppp_netif_init()            — lwip_init() + pppos_create() + ppp_connect()
 *                                    kicks off the self-scheduling ppp_timer_action
 *   (no main-loop polling needed)
 *
 * ── PPP IP address assignment ─────────────────────────────────────────────
 * Addresses are negotiated via IPCP.  The STM32 side requests 0.0.0.0 and
 * accepts whatever the peer (pppd) assigns.  On the host, run pppd as:
 *
 *   sudo pppd /dev/tty.usbserial-xxx 921600 10.0.0.1:10.0.0.2 noauth local nodetach
 *
 * where 10.0.0.1 is the host end and 10.0.0.2 is assigned to the STM32.
 *
 * ── Link-down handling ───────────────────────────────────────────────────
 * If the link drops (PPPERR_CONNECT or PPPERR_PEERDEAD) ppp_connect() is
 * called again with a short hold-off to renegotiate automatically.
 */

#include "lwip/opt.h"
#include "lwip/init.h"
#include "lwip/timeouts.h"
#include "lwip/ip_addr.h"
#include "lwip/dns.h"
#include "netif/ppp/ppp.h"
#include "netif/ppp/pppos.h"
#include "lwip/apps/sntp.h"

#include "tea.h"

#include "ppp_netif.h"
#include "ppp_transport_usart1.h"
#include "printers.h"   /* print(), printDec(), printCr() → USART2 CLI */
#include "clocks.h"     /* set_utc()                                    */

/* ── sntp_rtc_set — SNTP_SET_SYSTEM_TIME() hook ─────────────────────────
 *
 * Called by the lwIP SNTP client when a valid time response arrives.
 * sec is passed directly to set_utc() which handles epoch conversion
 * internally.
 */
void sntp_rtc_set(uint32_t sec)
{
    print("[SNTP] sync utc="); printuDec(sec); printCr();
    set_utc(sec);
}

/* ── Module state ────────────────────────────────────────────────────────── */

static ppp_pcb      *s_ppp;         /* PPP control block                    */
static struct netif  s_ppp_netif;   /* lwIP network interface               */

/* ── ppp_diag_phase — names for PPP phase codes ─────────────────────────── */
static const char * const s_phase_name[] = {
    "DEAD","MASTER","HOLDOFF","INIT","SERIALCONN","DORMANT",
    "ESTABLISH","AUTH","CALLBACK","NETWORK","RUNNING",
    "TERMINATE","DISCONNECT"
};
#define PHASE_NAME(p) ((p)<13 ? s_phase_name[(p)] : "?")

/* ── ppp_notify_phase_cb — fired on every PPP phase change ──────────────── */
static void ppp_notify_phase_cb(ppp_pcb *pcb, u8_t phase, void *ctx)
{
    (void)pcb; (void)ctx;
    print("[PPP] phase->"); print(PHASE_NAME(phase));
    print("  ipcp="); printDec(s_ppp->ipcp_fsm.state); printCr();
}

/* ── PPP output callback ─────────────────────────────────────────────────
 *
 * Called by lwIP PPP when it has HDLC-framed bytes to transmit.  We push
 * them to the USART1 TX queue which drains via the TXE interrupt.
 */
static u32_t ppp_output_cb(ppp_pcb *pcb, const void *data, u32_t len, void *ctx)
{
    (void)pcb;
    (void)ctx;
    ppp_usart1_output((const uint8_t *)data, len);
    return len;
}

/* ── PPP link status callback ────────────────────────────────────────────
 *
 * Invoked when the PPP link state changes (phase callbacks must be enabled
 * via PPP_NOTIFY_PHASE=1 in lwipopts.h).
 *
 * err_code values of interest:
 *   PPPERR_NONE       — link is up; netif has valid IP, gateway, DNS
 *   PPPERR_USER       — ppp_close() was called by user code
 *   PPPERR_CONNECT    — connection attempt failed (LCP/IPCP timeout)
 *   PPPERR_PEERDEAD   — keepalive timeout; peer went silent
 *   PPPERR_AUTHFAIL   — authentication rejected
 */
static void ppp_link_status_cb(ppp_pcb *pcb, int err_code, void *ctx)
{
    (void)ctx;

    switch (err_code) {

    case PPPERR_NONE: {
        /* Link is up — IPCP negotiation succeeded.                        */
        print("[PPP] LINK UP  ipcp=");
        printDec(s_ppp->ipcp_fsm.state); printCr();

        /* Start SNTP.
         * Server 0: hardcoded Cloudflare NTP IP — bypasses DNS, confirms
         *           routing.  If this syncs, routing is fine; switch to
         *           pool.ntp.org once NAT/forwarding is confirmed working.
         * Server 1: pool.ntp.org via DNS — requires ip_forwarding+NAT on
         *           the Mac (see comment in ppp_netif_init).               */
        sntp_setoperatingmode(SNTP_OPMODE_POLL);
        ip_addr_t ntp_ip;
        IP4_ADDR(&ntp_ip, 162, 159, 200, 123);   /* time.cloudflare.com   */
        sntp_setserver(0, &ntp_ip);
        sntp_setservername(1, "pool.ntp.org");
        sntp_init();
        /* sntp_enabled() returns 1 if udp_new_ip_type() succeeded and the
         * PCB was created.  0 here means SNTP will never send anything.   */
        print("[SNTP] init  enabled="); printDec(sntp_enabled());
        print("  ip=162.159.200.123  name=pool.ntp.org"); printCr();
        break;
    }

    case PPPERR_USER:
        print("[PPP] user close"); printCr();
        sntp_stop();
        break;

    default:
        print("[PPP] err="); printDec(err_code);
        print("  lcp="); printDec(s_ppp->lcp_fsm.state);
        print("  ipcp="); printDec(s_ppp->ipcp_fsm.state); printCr();
        sntp_stop();
        ppp_connect(pcb, 5);   /* hold-off in seconds                     */
        break;
    }
}

/* ── ppp_timer_action — self-rescheduling lwIP timer driver ──────────────
 *
 * Calls sys_check_timeouts() to service all expired lwIP timers, then asks
 * lwIP exactly when the next timer is due (sys_timeouts_sleeptime()) and
 * reschedules itself for that moment via in(msec(...)).
 *
 * This means the CPU is only woken for lwIP work when lwIP actually needs
 * it — no polling.  The 1-second cap prevents the action from going silent
 * indefinitely during idle periods when no PPP timers are pending.
 *
 * The chain is started by ppp_netif_init() via later() and runs forever.
 */
static void ppp_timer_action(void)
{
    /* Print IPCP FSM state every ~5 seconds while link is not RUNNING.
     * Cycle counter increments once per ppp_timer_action call (≤1 s each). */
    static uint8_t s_tick;
    if (++s_tick >= 5 && s_ppp->phase != PPP_PHASE_RUNNING) {
        s_tick = 0;
        print("[PPP] ph="); print(PHASE_NAME(s_ppp->phase));
        /* During LCP (ESTABLISH) show the LCP FSM; otherwise show IPCP.    */
        if (s_ppp->phase <= PPP_PHASE_ESTABLISH) {
            print(" lcp=");  printDec(s_ppp->lcp_fsm.state);
            print(" rtx=");  printDec(s_ppp->lcp_fsm.retransmits);
        } else {
            print(" ipcp="); printDec(s_ppp->ipcp_fsm.state);
            print(" rtx=");  printDec(s_ppp->ipcp_fsm.retransmits);
        }
        printCr();
    }

    sys_check_timeouts();

    uint32_t sleep_ms = sys_timeouts_sleeptime();

    /* Cap at 1 s: keeps the chain alive when lwIP reports no pending
     * timers (INFINITE = 0xFFFFFFFF), and bounds worst-case wakeup
     * latency for any new timer created after the last reschedule.        */
    if (sleep_ms > 1000) sleep_ms = 1000;

    if (sleep_ms == 0) {
        later(ppp_timer_action);            /* already due: next cycle      */
    } else {
        in(msec(sleep_ms), ppp_timer_action);
    }
}

/* ── ppp_netif_init ──────────────────────────────────────────────────────
 *
 * Initialise lwIP, create the PPPoS interface, and start LCP negotiation.
 * Kicks off the self-scheduling ppp_timer_action — no further calls needed
 * from outside this file.
 */
void ppp_netif_init(void)
{
    /* lwIP core init — must be called exactly once before any other
     * lwIP function.                                                       */
    lwip_init();

    /* Create the PPPoS (serial) PCB.
     * ppp_output_cb  — called when PPP wants to send bytes over USART1.
     * ppp_link_status_cb — called on link-up / link-down events.         */
    s_ppp = pppos_create(&s_ppp_netif,
                         ppp_output_cb,
                         ppp_link_status_cb,
                         NULL);

    /* Disable Protocol-Field-Compression (PFC) and Address/Control-Field-
     * Compression (ACFC) negotiation in both directions.
     *
     * When ACFC is negotiated the STM32 omits the 0xFF 0x03 header from its
     * outgoing frames immediately after LCP opens.  On macOS, pppd only
     * configures the kernel PPP driver to accept ACFC frames *after* it
     * receives LCP ConfAck — which is up to ~2 s later.  Frames arriving
     * in that window are dropped by the driver (bad FCS), so the STM32's
     * first IPCP ConfReq is silently discarded and never reaches pppd.
     * The 6-second retransmit timer is then the only recovery path, and it
     * may also fail if the kernel driver still isn't in ACFC mode.
     *
     * Disabling both options (want + allow) forces both sides to always
     * use the full 0xFF 0x03 / 2-byte protocol header, which macOS handles
     * reliably at all stages of negotiation.                                */
    ppp_set_neg_pcomp(s_ppp, 0);
    ppp_set_neg_accomp(s_ppp, 0);
    ppp_set_notify_phase_callback(s_ppp, ppp_notify_phase_cb);

    /* macOS timing fix: make IPCP passive so the board waits for pppd to
     * send the first IPCP ConfReq before sending its own.
     *
     * Without this, the board fires its IPCP ConfReq the instant LCP opens.
     * On macOS, pppd's kernel PPP driver needs a brief moment after LCP
     * completes before it forwards IPCP frames to user-space pppd.  That
     * first ConfReq (and sometimes the 6-second retransmits) lands in that
     * window and is silently dropped, so negotiation never finishes.
     *
     * With OPT_SILENT the IPCP FSM starts in STOPPED instead of REQSENT.
     * When pppd sends its first IPCP ConfReq (by which time the kernel
     * driver is fully ready), fsm_rconfreq() in STOPPED state calls
     * fsm_sconfreq() then sends a ConfAck — both sides exchange their
     * ConfReqs in one round-trip and IPCP opens cleanly.                    */
    s_ppp->ipcp_fsm.flags |= OPT_SILENT;

    /* Ask pppd for its DNS server address via IPCP option 129.
     * Without this, pcb->settings.usepeerdns stays 0 and lwIP never
     * includes the DNS option in its IPCP ConfReq, so pppd never
     * sends the address back and dns_getserver(0) stays 0.0.0.0.
     * Pair this with "ms-dns <addr>" on the pppd command line.     */
    ppp_set_usepeerdns(s_ppp, 1);

    /* macOS timing fix for LCP: same issue as IPCP above.
     *
     * The macOS kernel PPP driver discards the first frame that arrives
     * on a freshly-opened serial port — the board's immediate LCP ConfReq
     * lands in that window and is silently dropped.  pppd eventually sends
     * its own LCP ConfReq; with OPT_SILENT the board will respond to that
     * rather than re-sending ConfReqs that may also be dropped.
     *
     * With both FSMs passive the entire negotiation is driven by pppd,
     * which is already running and ready before any frame needs forwarding.*/
    s_ppp->lcp_fsm.flags |= OPT_SILENT;

    /* Make the PPP interface the default route for all outgoing traffic.  */
    ppp_set_default(s_ppp);

    /* Start LCP negotiation immediately (hold-off = 0 seconds).           */
    ppp_connect(s_ppp, 0);

    /* Kick off the self-rescheduling timer action.  From here on it drives
     * itself — no polling from the main loop is needed.                   */
    later(ppp_timer_action);
    namedAction(ppp_timer_action);
}

/* ── show_ppp — CLI command: print PPP link status ───────────────────────
 *
 * Prints phase, LCP and IPCP FSM states, and (when the link is up) the
 * local IP, peer IP, and DNS server address assigned by pppd.
 *
 * FSM states (RFC 1661 §4.1):
 *   0 INITIAL   1 STARTING  2 CLOSED    3 STOPPED
 *   4 CLOSING   5 STOPPING  6 REQSENT   7 ACKRCVD  8 ACKSENT  9 OPENED
 */
void show_ppp(void)
{
    static const char * const s_fsm[] = {
        "INITIAL","STARTING","CLOSED","STOPPED",
        "CLOSING","STOPPING","REQSENT","ACKRCVD","ACKSENT","OPENED"
    };
    #define FSM(s) ((unsigned)(s) < 10u ? s_fsm[(s)] : "?")

    print("phase: "); print(PHASE_NAME(s_ppp->phase)); printCr();

    print("LCP:   "); print(FSM(s_ppp->lcp_fsm.state));
    print("  rtx="); printDec(s_ppp->lcp_fsm.retransmits); printCr();

    print("IPCP:  "); print(FSM(s_ppp->ipcp_fsm.state));
    print("  rtx="); printDec(s_ppp->ipcp_fsm.retransmits); printCr();

    if (s_ppp->phase == PPP_PHASE_RUNNING) {
        print("local: ");
        print(ip4addr_ntoa(netif_ip4_addr(&s_ppp_netif)));   printCr();
        print("peer:  ");
        print(ip4addr_ntoa(netif_ip4_gw(&s_ppp_netif)));     printCr();
        print("DNS:   ");
        print(ipaddr_ntoa(dns_getserver(0)));                 printCr();
    }
}

/* ── ppp_netif_feed ──────────────────────────────────────────────────────
 *
 * Pass a buffer of raw serial bytes to the PPPoS state machine.
 * Called by the transport's rx action after draining the USART1 RX queue.
 */
void ppp_netif_feed(uint8_t *buf, uint32_t len)
{
    pppos_input(s_ppp, buf, (int)len);
}

