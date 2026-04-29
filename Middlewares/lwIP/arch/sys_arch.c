/**
 * @file  arch/sys_arch.c
 * @brief lwIP NO_SYS=1 platform services: time, critical sections, PRNG.
 *
 * Time source: TIM5 is a free-running 32-bit counter clocked at 100 µs per
 * tick (initialised by init_clocks() in clocks.c).  SysTick is DISABLED by
 * init_clocks() because the tea event scheduler owns that resource.
 * sys_now() divides TIM5->CNT by 10 to produce milliseconds.
 *
 * NOTE: do NOT use lwip_ms_ticks / SysTick for timing.  SysTick_Handler
 * never fires; lwip_ms_ticks stays at 0.  The extern declaration in
 * stm32f4xx_it.c is kept for build compatibility but is effectively dead.
 *
 * sys_arch_protect() / sys_arch_unprotect() save and restore the PRIMASK
 * register, giving lwIP a nestable critical section on bare metal.
 * cmsis_gcc.h provides __get_PRIMASK() / __disable_irq() / __set_PRIMASK()
 * without requiring the device-specific header.
 */

#include "lwip/opt.h"
#include "arch/sys_arch.h"
#include "cmsis_gcc.h"
#include "stm32f4xx_ll_tim.h"   /* LL_TIM_GetCounter()                       */
#include <stdint.h>

/* ── sys_now ─────────────────────────────────────────────────────────────── */

/*
 * TIM5 is a free-running 32-bit counter at 100 µs per tick.
 * Dividing by 10 gives milliseconds.  Wraps after ~4.9 days — acceptable
 * for embedded PPP; lwIP uses overflow-safe TIME_LESS_THAN comparisons.
 *
 * SysTick is disabled (init_clocks() clears SysTick->CTRL), so the old
 * lwip_ms_ticks approach is permanently broken on this platform.
 */
uint32_t sys_now(void)
{
    return LL_TIM_GetCounter(TIM5) / 10u;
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
    return LL_TIM_GetCounter(TIM5);   /* raw 100 µs ticks — good entropy      */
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
    if (s == 0) s = LL_TIM_GetCounter(TIM5) | 1u;   /* seed; avoid zero state */
    s ^= s << 13;
    s ^= s >> 17;
    s ^= s << 5;
    return s;
}
