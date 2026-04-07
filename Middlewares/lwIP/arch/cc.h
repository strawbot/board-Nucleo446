/**
 * @file  arch/cc.h
 * @brief lwIP compiler/platform port for ARM Cortex-M4 (GCC, little-endian).
 *
 * Placed in Middlewares/lwIP/arch/ which is on the include path so that
 * lwIP's own headers can find it as <arch/cc.h>.
 */

#ifndef LWIP_ARCH_CC_H
#define LWIP_ARCH_CC_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

/* ── Byte order ─────────────────────────────────────────────────────────── */
/* Cortex-M4 is always little-endian */
#ifndef BYTE_ORDER
#define BYTE_ORDER LITTLE_ENDIAN
#endif

/* ── Integer types ──────────────────────────────────────────────────────── */
typedef uint8_t     u8_t;
typedef int8_t      s8_t;
typedef uint16_t    u16_t;
typedef int16_t     s16_t;
typedef uint32_t    u32_t;
typedef int32_t     s32_t;
typedef uintptr_t   mem_ptr_t;

/* sys_prot_t: critical-section token (saved PRIMASK value).
 * Defined here rather than arch/sys_arch.h because lwip/sys.h uses it in
 * function declarations that appear regardless of NO_SYS, but only
 * arch/cc.h is guaranteed to be included by every lwIP header.            */
typedef uint32_t    sys_prot_t;

/* ── printf format specifiers ───────────────────────────────────────────── */
#define U16_F   "hu"
#define S16_F   "hd"
#define X16_F   "hx"
#define U32_F   "u"
#define S32_F   "d"
#define X32_F   "x"
#define SZT_F   "u"

/* ── Packed structures ──────────────────────────────────────────────────── */
#define PACK_STRUCT_BEGIN
#define PACK_STRUCT_END
#define PACK_STRUCT_FIELD(x)    x
#define PACK_STRUCT_STRUCT      __attribute__((packed))

/* ── Diagnostics ────────────────────────────────────────────────────────── */
/* Route LWIP_PLATFORM_DIAG to the CLI printer if desired; silenced for now */
#define LWIP_PLATFORM_DIAG(x)       do {} while (0)
#define LWIP_PLATFORM_ASSERT(x)     do {} while (0)

/* ── Randomness ─────────────────────────────────────────────────────────── */
/* Xorshift32 PRNG — no hardware dependency in this header; good enough for
 * PPP magic numbers.  Implemented in sys_arch.c.                            */
u32_t lwip_rand32(void);
#define LWIP_RAND()  lwip_rand32()

#endif /* LWIP_ARCH_CC_H */
