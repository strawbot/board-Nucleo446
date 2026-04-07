/**
 * @file  arch/sys_arch.h
 * @brief lwIP NO_SYS=1 system architecture stub.
 *
 * In NO_SYS mode lwIP requires no semaphores, no mutexes, and no threads.
 * The only mandatory service is sys_now() which returns milliseconds since
 * boot — implemented in sys_arch.c using a SysTick-driven counter.
 */

#ifndef LWIP_ARCH_SYS_ARCH_H
#define LWIP_ARCH_SYS_ARCH_H

#include <stdint.h>

/* sys_now() is declared in lwip/sys.h and implemented in sys_arch.c.
 * sys_prot_t is defined in arch/cc.h so it is visible to every lwIP header
 * via the lwip/arch.h → arch/cc.h include that all lwIP files pull in.    */

#endif /* LWIP_ARCH_SYS_ARCH_H */
