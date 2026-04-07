/**
 * @file  ppp_netif.h
 * @brief lwIP PPPoS network interface — init and feed.
 *
 * Call ppp_netif_init() once after peripheral initialisation.
 * The lwIP timer chain and RX action are self-scheduling from that point;
 * nothing needs to be called from the main loop.
 */

#ifndef PPP_NETIF_H_
#define PPP_NETIF_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief  Initialise lwIP and the PPPoS network interface, then start
 *         LCP negotiation toward the host pppd.
 *
 * Kicks off the self-rescheduling ppp_timer_action via later().
 * Must be called after MX_USART1_UART_Init() and ppp_usart1_transport_init().
 */
void ppp_netif_init(void);

/**
 * @brief  Feed a buffer of raw serial bytes to the PPPoS state machine.
 *
 * Called by the transport's rx action after draining the RX queue.
 * Wraps pppos_input() with the stored PPP PCB pointer.
 *
 * @param buf  Pointer to bytes received from USART1.
 * @param len  Number of bytes.
 */
void ppp_netif_feed(uint8_t *buf, uint32_t len);

/**
 * @brief  Print PPP link status to the CLI (USART2).
 *
 * Shows the current PPP phase, LCP and IPCP FSM states and retransmit
 * counters.  When the link is up also prints the local IP, peer IP, and
 * DNS server address.  Bound to the "show-ppp" CLI command.
 */
void show_ppp(void);

#ifdef __cplusplus
}
#endif

#endif /* PPP_NETIF_H_ */
