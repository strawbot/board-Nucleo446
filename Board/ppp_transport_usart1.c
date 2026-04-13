/**
 * @file  ppp_transport_usart1.c
 * @brief USART1 interrupt-driven transport for lwIP PPPoS.
 *
 * USART1 (PA9/PA10, 115200 8N1) carries the serial PPP link.  The remote
 * peer is a host running pppd in direct mode (no modem AT commands).
 *
 * ── TX path ──────────────────────────────────────────────────────────────
 * ppp_usart1_output() is called by the lwIP PPP output callback when PPP
 * has a frame ready to send.  Bytes are pushed into txq and the TXE
 * interrupt is enabled.  usart1_tx_irq() drains txq one byte per TXE
 * interrupt; when txq empties, TXE is disabled and TC is armed so we know
 * when the last byte has fully shifted out.
 *
 * ── RX path — 4-state machine ────────────────────────────────────────────
 * The state machine prevents the "action overflow" pattern where an ISR
 * firing during the drain loop would double-queue the rx action.
 *
 *   IDLE    — rxq empty, no action pending.
 *   QUEUED  — action is in the tea queue but has not started yet.
 *   RUNNING — action is executing; new bytes set REQUEUE so the action
 *             reschedules itself once in safe().
 *   REQUEUE — byte(s) arrived while RUNNING; action will reschedule.
 *
 * ISR transitions:
 *   IDLE    → QUEUED  + later()      (first byte: schedule action once)
 *   QUEUED  → QUEUED                 (action already coming)
 *   RUNNING → REQUEUE                (note "more data" for action)
 *   REQUEUE → REQUEUE                (already noted)
 *
 * Action start (inside safe()):
 *   QUEUED  → RUNNING
 *
 * Action end (inside safe()):
 *   RUNNING → IDLE                   (no new bytes arrived)
 *   REQUEUE → QUEUED + later()       (reschedule exactly once)
 *
 * ── Wiring required in stm32f4xx_it.c USART1_IRQHandler ─────────────────
 *   usart1_rx_irq()  — RXNE flag set and RXNE IT enabled
 *   usart1_tx_irq()  — TXE  flag set and TXE  IT enabled
 *   usart1_tc_irq()  — TC   flag set and TC   IT enabled
 */

#include <stdint.h>
#include <stdbool.h>

#include "stm32f4xx_ll_usart.h"

#include "tea.h"
#include "byteq.h"

#include "ppp_transport_usart1.h"
#include "ppp_netif.h"          /* ppp_netif_feed() */

/* ── TX queue ────────────────────────────────────────────────────────────
 * PPP frames are HDLC-escaped so a full 1500 B IP packet can expand to
 * ~3000 B worst-case.  2048 B covers typical frames at 115200 baud.
 */
static BQUEUE(2048, txq);

/* ── RX queue ────────────────────────────────────────────────────────────
 * Bytes accumulate here between the RXNE interrupt and the tea action.
 * 512 B covers several PPP frames given cooperative-scheduler latency.
 */
static BQUEUE(512, rxq);

/* ── RX state machine ────────────────────────────────────────────────────
 * Volatile: read and written from both interrupt and action contexts.
 */
typedef enum {
    RX_IDLE    = 0, /* rxq empty, no action pending                        */
    RX_QUEUED,      /* action in tea queue, not yet running                 */
    RX_RUNNING,     /* action executing; ISR sets REQUEUE if bytes arrive   */
    RX_REQUEUE,     /* byte(s) arrived while RUNNING; will reschedule       */
} rx_state_t;

static volatile rx_state_t rx_state = RX_IDLE;

/* Forward declaration — defined below after state machine is described. */
static void ppp_usart1_rx_action(void);

/* ── ppp_usart1_output ────────────────────────────────────────────────────
 *
 * Called synchronously by the lwIP PPP output callback (inside a tea
 * action — never from an interrupt).  Pushes bytes to txq and kicks TXE.
 */
void ppp_usart1_output(const uint8_t *data, uint32_t len)
{
    for (uint32_t i = 0; i < len; i++)
        pushbq(data[i], txq);
    if (qbq(txq))
        LL_USART_EnableIT_TXE(USART1);
}

/* ── usart1_tx_irq ───────────────────────────────────────────────────────
 *
 * Send one byte per TXE interrupt.  When txq empties: disable TXE and arm
 * TC so we get a final notification when the shift register drains.
 */
void usart1_tx_irq(void)
{
    if (qbq(txq)) {
        LL_USART_TransmitData8(USART1, pullbq(txq));
    } else {
        LL_USART_DisableIT_TXE(USART1);
        LL_USART_EnableIT_TC(USART1);
    }
}

/* ── usart1_tc_irq ───────────────────────────────────────────────────────
 *
 * Fires once the shift register drains after the last queued byte.
 * Disables TC to prevent spurious re-entry; clears the flag.
 */
void usart1_tc_irq(void)
{
    LL_USART_DisableIT_TC(USART1);
    LL_USART_ClearFlag_TC(USART1);
}

/* ── usart1_rx_irq ───────────────────────────────────────────────────────
 *
 * Called from USART1_IRQHandler on every received byte.
 * Drives the IDLE→QUEUED and RUNNING→REQUEUE transitions.
 * Never calls later() from QUEUED or REQUEUE so the action is queued
 * at most once at any point in time.
 */
void usart1_rx_irq(void)
{
    pushbq(LL_USART_ReceiveData8(USART1), rxq);
    switch (rx_state) {
    case RX_IDLE:
        rx_state = RX_QUEUED;
        later(ppp_usart1_rx_action);    /* first byte: schedule action      */
        break;
    case RX_RUNNING:
        rx_state = RX_REQUEUE;          /* tell action to reschedule        */
        break;
    default:                            /* QUEUED or REQUEUE: nothing to do */
        break;
    }
}

/* ── ppp_usart1_rx_action ────────────────────────────────────────────────
 *
 * Tea action.  Drains rxq and feeds the bytes to the PPPoS state machine.
 *
 * Atomically transitions QUEUED→RUNNING at entry and, at exit, either
 * returns to IDLE (no new bytes) or reschedules exactly once (REQUEUE).
 * Because the ISR only calls later() from IDLE, and the action only calls
 * later() from REQUEUE inside safe(), there is never more than one instance
 * of this action in the tea queue.
 */
static void ppp_usart1_rx_action(void)
{
    safe( rx_state = RX_RUNNING; )

    uint8_t  buf[64];
    uint32_t n;
    while (qbq(rxq)) {
        n = 0;
        while (n < sizeof(buf) && qbq(rxq))
            buf[n++] = pullbq(rxq);
        ppp_netif_feed(buf, n);
    }

    safe(
        if (rx_state == RX_REQUEUE) {
            rx_state = RX_QUEUED;
            later(ppp_usart1_rx_action);
        } else {
            rx_state = RX_IDLE;
        }
    )
}

/* ── ppp_usart1_transport_init ───────────────────────────────────────────
 *
 * Enable the USART1 RXNE interrupt.  USART1 itself (including NVIC) is
 * already configured by MX_USART1_UART_Init() in usart.c.
 */
void ppp_usart1_transport_init(void)
{
    LL_USART_EnableIT_RXNE(USART1);
}

// irq handler
void usart1_irq() {
    if (LL_USART_IsActiveFlag_RXNE(USART1) && LL_USART_IsEnabledIT_RXNE(USART1))
        usart1_rx_irq();
    if (LL_USART_IsActiveFlag_TXE(USART1)  && LL_USART_IsEnabledIT_TXE(USART1))
        usart1_tx_irq();
    if (LL_USART_IsActiveFlag_TC(USART1)   && LL_USART_IsEnabledIT_TC(USART1))
        usart1_tc_irq();
}

