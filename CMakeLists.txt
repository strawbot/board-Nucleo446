cmake_minimum_required(VERSION 3.22)

#
# This file is generated only once,
# and is not re-generated if converter is called multiple times.
#
# User is free to modify the file as much as necessary
#

# Setup compiler settings
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)


# Define the build type
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE "Debug")
endif()

# Set the project name
set(CMAKE_PROJECT_NAME Nucleo446)

# Enable compile command to ease indexing with e.g. clangd
set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

# Core project settings
project(${CMAKE_PROJECT_NAME})
message("Build type: " ${CMAKE_BUILD_TYPE})

# Enable CMake support for ASM and C languages
enable_language(C ASM)

# ── lwIP (PPPoS TCP/IP stack) via FetchContent ───────────────────────────────
# Fetches lwIP 2.2.0 stable from GitHub at CMake configure time.
# Requires network access on first configure; cached in the build tree.
include(FetchContent)
FetchContent_Declare(
    lwip
    GIT_REPOSITORY https://github.com/lwip-tcpip/lwip.git
    GIT_TAG        STABLE-2_2_0_RELEASE
    GIT_SHALLOW    TRUE
    GIT_PROGRESS   TRUE
)
FetchContent_MakeAvailable(lwip)

# Collect lwIP sources needed for PPPoS (serial PPP + IPv4 core).
# Using GLOB here is intentional — lwIP's file list is stable within a
# release and the CONFIGURE_DEPENDS flag ensures CMake re-runs if it
# ever changes.
file(GLOB LWIP_CORE_SRC   CONFIGURE_DEPENDS "${lwip_SOURCE_DIR}/src/core/*.c")
file(GLOB LWIP_IPV4_SRC   CONFIGURE_DEPENDS "${lwip_SOURCE_DIR}/src/core/ipv4/*.c")
file(GLOB LWIP_PPP_SRC    CONFIGURE_DEPENDS "${lwip_SOURCE_DIR}/src/netif/ppp/*.c")
file(GLOB LWIP_POLAR_SRC  CONFIGURE_DEPENDS "${lwip_SOURCE_DIR}/src/netif/ppp/polarssl/*.c")
set(LWIP_SNTP_SRC         "${lwip_SOURCE_DIR}/src/apps/sntp/sntp.c")

# Build lwIP as a separate object library so its compile flags are isolated.
add_library(lwip_ppp OBJECT
    ${LWIP_CORE_SRC}
    ${LWIP_IPV4_SRC}
    ${LWIP_PPP_SRC}
    ${LWIP_POLAR_SRC}
    ${LWIP_SNTP_SRC}
    # lwIP arch port — sys_now() implementation
    ${CMAKE_CURRENT_SOURCE_DIR}/Middlewares/lwIP/arch/sys_arch.c
)
target_include_directories(lwip_ppp PUBLIC
    # lwIP public headers
    ${lwip_SOURCE_DIR}/src/include
    # Our port headers: lwipopts.h and arch/ — must come after lwIP's own
    # includes so our overrides take effect
    ${CMAKE_CURRENT_SOURCE_DIR}/Middlewares/lwIP
)
# lwIP needs the CMSIS / LL headers (for core_cm4.h in arch/cc.h)
target_link_libraries(lwip_ppp PUBLIC stm32cubemx)

# ── Board application sources ────────────────────────────────────────────────
# NOTE: tea.h, byteq.h, cli.h, printers.h etc. are from the TimbreOS/TeaOS
# library.  Add the path to that library below if it is not already on the
# toolchain's default include search path.
set(BOARD_INCLUDE_DIR
    ${CMAKE_CURRENT_SOURCE_DIR}/Board
    # Robot/ — board-independent shared modules.  See ../Robot/README.md.
    ${CMAKE_CURRENT_SOURCE_DIR}/../Robot/diagnostics/canary
    # ${CMAKE_CURRENT_SOURCE_DIR}/../tea/include   # <-- uncomment and adjust
    #                                              #     if needed
)

set(BOARD_SOURCES
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/cli_transport_usart2.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/clocks.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/gpio_dump.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/help.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/mocks.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/nucleo_cli.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/syscalls_board.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/wordlist.c
    # PPP transport and netif (new)
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/ppp_transport_usart1.c
    ${CMAKE_CURRENT_SOURCE_DIR}/Board/ppp_netif.c
    # Robot/ shared modules opted into by this board.
    ${CMAKE_CURRENT_SOURCE_DIR}/../Robot/diagnostics/canary/canary.c
)

# Create an executable object type
add_executable(${CMAKE_PROJECT_NAME})

# Add STM32CubeMX generated sources
add_subdirectory(cmake/stm32cubemx)

# Link directories setup
target_link_directories(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined library search paths
)

# Add sources to executable
target_sources(${CMAKE_PROJECT_NAME} PRIVATE
    ${BOARD_SOURCES}
)

# Add include paths
target_include_directories(${CMAKE_PROJECT_NAME} PRIVATE
    ${BOARD_INCLUDE_DIR}
    # lwIP public headers (also transitively available via lwip_ppp)
    ${lwip_SOURCE_DIR}/src/include
    ${CMAKE_CURRENT_SOURCE_DIR}/Middlewares/lwIP
)

# Add project symbols (macros)
target_compile_definitions(${CMAKE_PROJECT_NAME} PRIVATE
    # Add user defined symbols
)

# Remove wrong libob.a library dependency when using cpp files
list(REMOVE_ITEM CMAKE_C_IMPLICIT_LINK_LIBRARIES ob)

# Add linked libraries
target_link_libraries(${CMAKE_PROJECT_NAME}
    stm32cubemx
    lwip_ppp
    # Add user defined libraries
)
