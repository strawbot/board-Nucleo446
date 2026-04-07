/**
 * @file  arch/sys_arch.c
 * @brief lwIP NO_SYS=1 platform services: time, critical sections, PRNG.
 *
 * SysTick is configured for 1 ms by LL_Init1msTick(84000000) in
 * SystemClock_Config().  lwip_ms_ticks is incremented by SysTick_Handler
 * in stm32f4xx_it.c; sys_now() reads it.
 *
 * sys_arch_protect() / sys_arch_unprotect() save and restore the PRIMASK
 * register, giving lwIP a nestable critical section on bare metal.
 * cmsis_gcc.h provides __get_PRIMASK() / __disable_irq() / __set_PRIMASK()
 * without requiring the device-specific header.
 */

#include "lwip/opt.h"
#include "arch/sys_arch.h"
#include "cmsis_gcc.h"
#include <stdint.h>

/* ── sys_now ─────────────────────────────────────────────────────────────── */

/* Millisecond tick counter — incremented in SysTick_Handler */
volatile uint32_t lwip_ms_ticks = 0;

uint32_t sys_now(void)
{
    return lwip_ms_ticks;
}

/* ── sys_arch_protect / sys_arch_unprotect ───────────────────────────────── */
/*
 * lwip/sys.h declares these regardless of NO_SYS.  They provide a nestable
 * critical section: protect() saves and disables interrupts; unprotect()
 * restores the saved PRIMASK so nested calls work correctly.
 */

sys_prot_t sys_arch_protect(void)
{
    uint32_t primask = __get_PRIMASK();
    __disable_irq();
    return primask;
}

void sys_arch_unprotect(sys_prot_t pval)
{
    __set_PRIMASK(pval);
}

/* ── sys_jiffies ─────────────────────────────────────────────────────────── */
/*
 * Used by PPP magic.c as an entropy source for LCP magic-number generation.
 * On bare metal there is no kernel jiffy counter; returning the ms tick is
 * sufficient — it provides real entropy at startup time when it differs
 * between resets, and magic.c XORs multiple calls together anyway.
 */

u32_t sys_jiffies(void)
{
    return lwip_ms_ticks;
}

/* ── lwip_rand32 ─────────────────────────────────────────────────────────── */
/*
 * Xorshift32 PRNG.  Used by LWIP_RAND() for PPP magic numbers and similar.
 * Seeded on first call from the ms tick counter so two boards powered up at
 * slightly different times will diverge immediately.
 */

uint32_t lwip_rand32(void)
{
    static uint32_t s = 0;
    if (s == 0) s = lwip_ms_ticks | 1u;   /* seed; avoid zero state */
    s ^= s << 13;
    s ^= s >> 17;
    s ^= s << 5;
    return s;
}
