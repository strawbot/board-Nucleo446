# Nucleo446/ — Binding rules for Claude

This folder is the Nucleo446 board project (STM32F446, STM32CubeIDE, CMake).
Authoritative project-wide rules live at the top-level `CLAUDE.md` and at
`Robot/CLAUDE.md`. Read those first; the rules below are the Nucleo446-
specific reinforcements.

## Sibling-ignorance

Nucleo446 must not reach into any other board folder. Do not include from,
reference paths inside, or copy-paste out of `Nano/`, `Discovery/`,
`Nucleo411/`, `PNucleo/`, or `TIVA/`. If another board has a feature
Nucleo446 also wants, factor it into `Robot/` and compose it here — never
cross-link.

## Compose from Robot, don't duplicate it

Shared features live in `Robot/`. Nucleo446 adopts them by:

1. Adding `../Robot/` as a linked source folder in STM32CubeIDE (one-time),
   and adding the relevant Robot sources/includes to Nucleo446's
   `CMakeLists.txt`.
2. Calling `feature_init()` (and any hook registrations) from the startup
   path.
3. Supplying hardware shims the feature requests via its `feature_bind_hw()`
   API — shims live **here**, in Nucleo446.

## lwIP — the split

Keep only the Nucleo446-specific port in `Nucleo446/Middlewares/lwIP/`:
`lwipopts.h`, `sys_arch.*`, `cc.h`, `ethernetif.*`, and the PHY/MAC glue.
The protocol core (`src/core/`, `src/api/`, generic `src/netif/`) must not
be duplicated here. It lives once under `Robot/net/lwip/` and is pulled in
through Nucleo446's CMake. The current `Nucleo446/Middlewares/Third_Party/
lwIP` tree is a candidate for consolidation against Discovery's copy into
`Robot/net/lwip/`; when doing so, delete the duplicate core here and
preserve only the port.

## What belongs in Nucleo446/

- `Core/`, `Drivers/`, `Middlewares/` (less the lwIP core), STM32CubeIDE
  artifacts (`.ioc`, `.launch`, linker scripts, `startup_stm32f446xx.s`).
- The Nucleo446 lwIP port and any PHY-specific driver.
- Board-specific CLI words (anything that reads STM32F446 registers,
  dumps HAL state, etc.). Register with `cli_register(...)` from a
  Nucleo446 init function.
- The Nucleo446 `main` that wires Robot features together.

## What does NOT belong in Nucleo446/

- Board-agnostic protocol code or diagnostics. Those belong in `Robot/`.
- A private copy of the lwIP protocol core.
- Anything another board would need to copy to use.

## When adding a feature

If it could run on any other board with hardware glue swapped out, factor
it into `Robot/` first, then adopt it here. Do not implement as a
Nucleo446-local module that later has to be generalized.
