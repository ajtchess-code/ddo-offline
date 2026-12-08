#pragma once
/**
 * dndpl_wire_hook_abi.h — Recovered Win64 ABI for DDO's dndpl.dll / pl.dll / plc.dll wire logger hooks
 *
 * Binary target: Dungeons & Dragons Online x64 (dndclient64.exe)
 * All virtual addresses and field offsets verified via static disassembly & decompilation in Ghidra.
 *
 * Loader Precedence (Observed):
 *   1. Front-end / Launcher-client NetEngine loader (FUN_1408bf120 @ 0x1408bf120):
 *        LoadLibraryA("dndpl.dll") || LoadLibraryA("plc.dll")
 *      Resolves GetProcAddress("LogWireDataReceived") -> conn_cfg[0x77] (+0x3b8)
 *               GetProcAddress("LogWireDataSent")     -> conn_cfg[0x78] (+0x3c0)
 *      Passed by FUN_1408be080 (arg = param_1 + 0x3b8) -> FUN_140c909b0 -> vtable[+0x110] (FUN_140c90560)
 *      -> FUN_140ca2850(net_conn, wire_cfg).
 *
 *   2. Alternate / Core NetEngine loader (FUN_1402c3b80 @ 0x1402c3b80, called by FUN_1402b5a70 @ 0x1402b5a70):
 *        LoadLibraryA("dndpl.dll") || LoadLibraryA("pl.dll")
 *      Resolves GetProcAddress("LogWireDataReceived") -> wire_cfg[0] (+0x00)
 *               GetProcAddress("LogWireDataSent")     -> wire_cfg[1] (+0x08)
 *      Populates same 5-QWORD wire hook block before connecting via FUN_1402c12c0.
 *
 * NetConn Callback Block (FUN_140ca2850 @ 0x140ca2850 copies 0x28 bytes from wire_cfg to net_conn + 0x1c0):
 *   net_conn + 0x1c0 (qword[0x38]) = wire_cfg[0] : LogWireDataReceived (pre-decrypt raw UDP recvfrom)
 *   net_conn + 0x1c8 (qword[0x39]) = wire_cfg[1] : LogWireDataSent     (post-encrypt wire UDP sendto)
 *   net_conn + 0x1d0 (qword[0x3a]) = wire_cfg[2] : Optional post-decrypt recv callback
 *   net_conn + 0x1d8 (qword[0x3b]) = wire_cfg[3] : Optional pre-encrypt send callback
 *   net_conn + 0x1e0 (qword[0x3c]) = wire_cfg[4] : void *user_ctx (passed in RDX to all 4 callbacks)
 *
 * Calling Convention (Win64 ABI):
 *   RCX = const TurbineWirePacketInfo *pkt
 *   RDX = void *user_ctx (value from net_conn + 0x1e0)
 *   Return value ignored (void).
 */

#include <stdint.h>
#include <winsock2.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Stack-allocated descriptor passed in RCX to LogWireDataReceived and LogWireDataSent.
 * Observed construction at:
 *   - 0x140ca0552..0x140ca0585 (FUN_140ca04b0, raw recvfrom wire log)
 *   - 0x140ca0701..0x140ca073b (FUN_140ca04b0, post-decrypt recv log)
 *   - 0x140ca1847..0x140ca18a2 (FUN_140ca1460, pre-encrypt send log)
 *   - 0x140ca18dc..0x140ca190e (FUN_140ca1460, post-encrypt wire send log)
 */
typedef struct TurbineWirePacketInfo {
    uint32_t               flags_or_size; /* +0x00: Always set to 0x40 (64) at all 4 call sites */
    uint32_t               _pad04;        /* +0x04 */
    const struct sockaddr *peer_addr;     /* +0x08: Remote sockaddr* (recvfrom source / sendto dest) */
    uint32_t               first_len;     /* +0x10: Byte length of buffers[0] (recv: total recvfrom bytes) */
    uint32_t               _pad14;        /* +0x14 */
    const uint8_t         *first_buf;     /* +0x18: Pointer to buffers[0].buf */
    const WSABUF          *buffers;       /* +0x20: Array of Win64 WSABUF { u_long len; CHAR *buf; } */
    uint32_t               buffer_count;  /* +0x28: Number of WSABUF elements (recv=1; send>=1) */
    uint32_t               _pad2c;        /* +0x2c */
} TurbineWirePacketInfo; /* Used fields span +0x00..+0x2b (recv appends inline 16B WSABUF at +0x30 -> 0x40 total) */

typedef void (*LogWireDataFn)(const TurbineWirePacketInfo *pkt, void *user_ctx);

/**
 * Export 1: LogWireDataReceived
 *   Call site: 0x140ca0585 inside FUN_140ca04b0 (immediately after recvfrom(), BEFORE link-layer XOR/channel decrypt).
 *   Pipeline stage: RAW UDP WIRE DATAGRAM (still encrypted/compressed if session crypto is active;
 *                   buffer_count == 1; peer_addr points to from_sockaddr at net_conn_pkt + 0x1f0).
 *   Note: Post-decrypt packet (after *plVar5 + 0x40 and zero-prefix strip) is dispatched separately to
 *         net_conn + 0x1d0 at 0x140ca073b, NOT to LogWireDataReceived.
 */
__declspec(dllexport) void LogWireDataReceived(const TurbineWirePacketInfo *pkt, void *user_ctx);

/**
 * Export 2: LogWireDataSent
 *   Call site: 0x140ca190e inside FUN_140ca1460 (immediately AFTER FUN_140c9a390 encryption, right BEFORE FUN_140ca1090/sendto()).
 *   Pipeline stage: RAW UDP WIRE DATAGRAM (already encrypted via FUN_140c9a390 when crypto is active;
 *                   if encrypted, buffers[0] holds the single coalesced ciphertext datagram;
 *                   if unencrypted/pre-handshake, buffers may have buffer_count >= 1 fragments).
 *   Note: Pre-encrypt plaintext fragments are dispatched separately to net_conn + 0x1d8 at 0x140ca18a2,
 *         NOT to LogWireDataSent.
 */
__declspec(dllexport) void LogWireDataSent(const TurbineWirePacketInfo *pkt, void *user_ctx);

#ifdef __cplusplus
}
#endif
