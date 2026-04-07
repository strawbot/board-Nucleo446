/**
 * @file  ppp_transport_usart1.h
 * @brief USART1 byte-transport for lwIP PPPoS.
 *
 * USART1 (PA9 TX / PA10 RX, 115200 8N1) is the PPP serial link to the
 * host running pppd.  TX is interrupt-driven via TXE; RX via RXNE with a
 * 4-state machine (IDLE/QUEUED/RUNNING/REQUEUE) to prevent action-queue
 * overflow.
 *
 * IRQ functions (call from USART1_IRQHandler in stm32f4xx_it.c):
 *   usart1_rx_irq()  — RXNE flag set and IT enabled
 *   usart1_tx_irq()  — TXE  flag set and IT enabled
 *   usart1_tc_irq()  — TC   flag set and IT enabled
 */

#ifndef PPP_TRANSPORT_USART1_H_
#define PPP_TRANSPORT_USART1_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/** Enable USART1 RXNE interrupt — call once after MX_USART1_UART_Init(). */
void ppp_usart1_transport_init(void);

/** Called from USART1_IRQHandler when RXNE flag + IT active. */
void usart1_rx_irq(void);

/** Called from USART1_IRQHandler when TXE flag + IT active. */
void usart1_tx_irq(void);

/** Called from USART1_IRQHandler when TC flag + IT active. */
void usart1_tc_irq(void);

/**
 * @brief Enqueue bytes for transmission over USART1.
 *
 * Called synchronously from the lwIP PPP output callback (which runs
 * inside a tea action).  Bytes are pushed to the TX ring buffer and the
 * TXE interrupt is enabled to drain it.
 *
 * @param data  Pointer to bytes to send.
 * @param len   Number of bytes.
 */
void ppp_usart1_output(const uint8_t *data, uint32_t len);

#ifdef __cplusplus
}
#endif

#endif /* PPP_TRANSPORT_USART1_H_ */
