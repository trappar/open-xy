/// @file
// Unified memory pool for OP-XY 1.2.1 full-memory layout: main heap (C++ new/delete),
// sample allocations and the C-library malloc all share one dlmalloc mspace under the
// main heap's mutex. Linked only when the full-memory layout option is enabled.
#include "Stock.hpp"

using opxy::u32;
using opxy::platform::Address;
using opxy::platform::stock;

namespace {

struct Heap {
    void* mutex;
    void* ms;
};

struct Info {
    u32 fields[10];
};

// Non-SDRAM stock locations (L2 SRAM, L1 data and Boot ROM) do not move with the layout.
const u32 kMainHeap = 0x08036aa4u;
const u32 kMainReady = 0x11b006c0u;
const u32 kStockMemcpy = 0x040201c4u;

// Full-memory layout geometry (profiles/opxy-1.2.1-full-memory.json).
// The unified pool starts at a 64 KiB boundary immediately above the linked Open-XY module
// and runs to 0x8ffff000 (leaving the top 4 KiB page for stock GUI's fixed record).
OPXY_STOCK_AT(kPoolEnd, 8ffff000);
OPXY_STOCK_AT(kBootScreen, 8c000000);
const u32 kPoolAlignMask = 0xffffu;
const u32 kGuarantee = 21u << 20;    // 20 MiB stock main heap + 1 MiB C library floor
const u32 kStartupEnd = 0x80040000u; // C-library allocations before main heap is ready
const u32 kScreenTo = 0x80080000u;   // Moved primary framebuffer (0x8c000000 -> 0x80080000)
const u32 kScreenBytes = 0x3c000u;
const u32 kConvertSlotA =
    0x800c0000u; // Fixed 8-byte pointer pair in unused [0x800c0000, 0x80100000)
const u32 kConvertSlotB = 0x800c0004u;
const u32 kConvertCurrent = 0x914u;
const u32 kConvertSize = 0x580898u;

inline Heap& mainHeap()
{
    return *reinterpret_cast<Heap*>(kMainHeap);
}
inline bool mainReady()
{
    return *reinterpret_cast<const volatile unsigned char*>(kMainReady) != 0;
}
inline void* volatile& convertSlot(u32 address)
{
    return *reinterpret_cast<void* volatile*>(address);
}

inline void* msMalloc(void* ms, u32 n)
{
    return stock<void*(void*, u32)>(OPXY_STOCK(8c048788))(ms, n);
}
inline void* msMemalign(void* ms, u32 align, u32 n)
{
    return stock<void*(void*, u32, u32)>(OPXY_STOCK(8c049060))(ms, align, n);
}
inline void msFree(void* ms, void* p)
{
    stock<void(void*, void*)>(OPXY_STOCK(8c048a26))(ms, p);
}
inline int semTake(void* mutex, u32 wait)
{
    return stock<int(void*, u32)>(OPXY_STOCK(8c03e6f4))(mutex, wait);
}
inline int queueSend(void* mutex, const void* item, u32 wait, u32 position)
{
    return stock<int(void*, const void*, u32, u32)>(OPXY_STOCK(8c03e9c8))(mutex, item, wait,
                                                                          position);
}
inline void* romMemcpy(void* to, const void* from, u32 n)
{
    return reinterpret_cast<void* (*)(void*, const void*, u32)>(kStockMemcpy)(to, from, n);
}

inline u32 chunkSize(void* p)
{
    return reinterpret_cast<u32*>(p)[-1] & ~7u;
}
inline u32 poolSize()
{
    const Address base = reinterpret_cast<Address>(mainHeap().ms) & ~Address(kPoolAlignMask);
    const Address end = reinterpret_cast<Address>(kPoolEnd.pointer());
    return base && base < end ? end - base : 0u;
}
inline bool isEarly(void* p)
{
    return reinterpret_cast<Address>(p) < kStartupEnd;
}
inline void lockPool()
{
    semTake(mainHeap().mutex, ~0u);
}
inline void unlockPool()
{
    queueSend(mainHeap().mutex, nullptr, 0, 0);
}

} // namespace

extern "C" {

/// @brief Runtime accounting for the unified memory pool (diagnostic inspection).
struct PoolState {
    u32 heapUsed;
    u32 sampleUsed;
    u32 heapPeak;
    u32 samplePeak;
    u32 refused;
    u32 cUsed;
};

PoolState sdk_pool_state __asm__("sdk_pool_state");

void* sdkPoolCMallocStock(u32 heap, u32 n) __asm__("sdk_pool_c_malloc_stock");
void sdkPoolCFreeStock(u32 heap, void* p) __asm__("sdk_pool_c_free_stock");
void* sdkPoolCReallocStock(u32 heap, void* p, u32 n) __asm__("sdk_pool_c_realloc_stock");
int sdkPoolConvertStock(void* file, u32 major, u32 minor,
                        void* project) __asm__("sdk_pool_convert_stock");

u32 sdkPoolScreenStart(u32 r0) __asm__("sdk_pool_screen_start");
void* sdkPoolHMalloc(void* ms, u32 n) __asm__("sdk_pool_h_malloc");
void* sdkPoolHMemalign(void* ms, u32 align, u32 n) __asm__("sdk_pool_h_memalign");
void sdkPoolHFree(void* ms, void* p) __asm__("sdk_pool_h_free");
void* sdkPoolSMutex() __asm__("sdk_pool_s_mutex");
void* sdkPoolSMspace() __asm__("sdk_pool_s_mspace");
u32 sdkPoolSLimit(void* ms, u32 n) __asm__("sdk_pool_s_limit");
void* sdkPoolSMemalign(void* ms, u32 align, u32 n) __asm__("sdk_pool_s_memalign");
void sdkPoolSFree(void* ms, void* p) __asm__("sdk_pool_s_free");
Info sdkPoolSInfo(void* ms) __asm__("sdk_pool_s_info");
u32 sdkPoolSCapacity() __asm__("sdk_pool_s_capacity");
void* sdkPoolCMalloc(u32 heap, u32 n) __asm__("sdk_pool_c_malloc");
void sdkPoolCFree(u32 heap, void* p) __asm__("sdk_pool_c_free");
void* sdkPoolCRealloc(u32 heap, void* p, u32 n) __asm__("sdk_pool_c_realloc");
int sdkPoolConvert(void* file, u32 major, u32 minor, void* project) __asm__("sdk_pool_convert");

namespace {

inline void addHeap(void* p)
{
    sdk_pool_state.heapUsed += chunkSize(p);
    if (sdk_pool_state.heapUsed > sdk_pool_state.heapPeak) {
        sdk_pool_state.heapPeak = sdk_pool_state.heapUsed;
    }
}

} // namespace

/// @brief Copy the bootloader splash image into the moved framebuffer and clear conversion slots.
u32 sdkPoolScreenStart(u32 r0)
{
    const volatile u32* from = reinterpret_cast<const volatile u32*>(kBootScreen.pointer());
    volatile u32* to = reinterpret_cast<volatile u32*>(kScreenTo);
    for (u32 k = 0; k < kScreenBytes / 4; ++k) {
        to[k] = from[k];
    }
    convertSlot(kConvertSlotA) = nullptr;
    convertSlot(kConvertSlotB) = nullptr;
    return r0;
}

/// @brief Main heap malloc wrapper (called with main heap lock held).
void* sdkPoolHMalloc(void* ms, u32 n)
{
    void* p = msMalloc(ms, n);
    if (p) {
        addHeap(p);
    }
    return p;
}

/// @brief Main heap memalign wrapper (called with main heap lock held).
void* sdkPoolHMemalign(void* ms, u32 align, u32 n)
{
    void* p = msMemalign(ms, align, n);
    if (p) {
        addHeap(p);
    }
    return p;
}

/// @brief Main heap free wrapper (called with main heap lock held).
void sdkPoolHFree(void* ms, void* p)
{
    if (p) {
        sdk_pool_state.heapUsed -= chunkSize(p);
    }
    msFree(ms, p);
}

/// @brief Share main heap mutex with the sample allocator.
void* sdkPoolSMutex()
{
    return mainHeap().mutex;
}

/// @brief Share main heap dlmalloc mspace with the sample allocator.
void* sdkPoolSMspace()
{
    return mainHeap().ms;
}

/// @brief Keep the unified pool unlimited for samples (bounded by system guarantee).
u32 sdkPoolSLimit(void*, u32 n)
{
    return n;
}

/// @brief Allocate sample memory while preserving the system heap guarantee.
void* sdkPoolSMemalign(void* ms, u32 align, u32 n)
{
    const u32 keep =
        kGuarantee > sdk_pool_state.heapUsed ? kGuarantee - sdk_pool_state.heapUsed : 0;
    const u32 total = poolSize();
    if (n > total) {
        return nullptr;
    }
    void* probe = msMalloc(ms, n + align + keep + 64u);
    if (!probe) {
        ++sdk_pool_state.refused;
        return nullptr;
    }
    msFree(ms, probe);
    void* p = msMemalign(ms, align, n);
    if (p) {
        sdk_pool_state.sampleUsed += chunkSize(p);
        if (sdk_pool_state.sampleUsed > sdk_pool_state.samplePeak) {
            sdk_pool_state.samplePeak = sdk_pool_state.sampleUsed;
        }
    }
    return p;
}

/// @brief Free sample memory and update sample accounting.
void sdkPoolSFree(void* ms, void* p)
{
    if (p) {
        sdk_pool_state.sampleUsed -= chunkSize(p);
    }
    msFree(ms, p);
}

/// @brief Report sample-only memory usage to the OP-XY memory meter.
Info sdkPoolSInfo(void*)
{
    // The explicit loop keeps the Blackfin compiler from emitting a larger clear.
    Info info; // NOLINT(cppcoreguidelines-pro-type-member-init)
    for (u32 k = 0; k != 10; ++k) {
        info.fields[k] = 0;
    }
    info.fields[7] = sdk_pool_state.sampleUsed;
    return info;
}

/// @brief Report total sample pool capacity after reserving the system guarantee.
u32 sdkPoolSCapacity()
{
    const u32 total = poolSize();
    const u32 floor = sdk_pool_state.heapUsed > kGuarantee ? sdk_pool_state.heapUsed : kGuarantee;
    return total > floor ? total - floor : 0u;
}

/// @brief Route C-library malloc to the unified pool once the main heap is initialized.
void* sdkPoolCMalloc(u32 heap, u32 n)
{
    if (!mainReady()) {
        return sdkPoolCMallocStock(heap, n);
    }
    lockPool();
    void* p = sdkPoolHMalloc(mainHeap().ms, n);
    if (p) {
        sdk_pool_state.cUsed += chunkSize(p);
    }
    unlockPool();
    return p;
}

/// @brief Route C-library free to the early startup heap or unified pool.
void sdkPoolCFree(u32 heap, void* p)
{
    if (!p) {
        return;
    }
    if (isEarly(p)) {
        sdkPoolCFreeStock(heap, p);
        return;
    }
    lockPool();
    sdk_pool_state.cUsed -= chunkSize(p);
    sdkPoolHFree(mainHeap().ms, p);
    unlockPool();
}

/// @brief Route C-library realloc to the early startup heap or unified pool.
void* sdkPoolCRealloc(u32 heap, void* p, u32 n)
{
    if (!p) {
        return sdkPoolCMalloc(heap, n);
    }
    if (isEarly(p)) {
        return sdkPoolCReallocStock(heap, p, n);
    }
    if (!n) {
        sdkPoolCFree(heap, p);
        return nullptr;
    }
    const u32 have = chunkSize(p) - 4u;
    if (n <= have) {
        return p;
    }
    void* q = sdkPoolCMalloc(heap, n);
    if (q) {
        romMemcpy(q, p, have);
        sdkPoolCFree(heap, p);
    }
    return q;
}

/// @brief Allocate the two legacy project conversion buffers on demand from the unified pool.
int sdkPoolConvert(void* file, u32 major, u32 minor, void* project)
{
    if (((major << 8) | minor) == kConvertCurrent) {
        return sdkPoolConvertStock(file, major, minor, project);
    }
    lockPool();
    void* a = sdkPoolHMalloc(mainHeap().ms, kConvertSize);
    void* b = a ? sdkPoolHMalloc(mainHeap().ms, kConvertSize) : nullptr;
    unlockPool();
    int ok = 0;
    if (b) {
        volatile u32* pa = static_cast<volatile u32*>(a);
        volatile u32* pb = static_cast<volatile u32*>(b);
        for (u32 k = 0; k < kConvertSize / 4; ++k) {
            pa[k] = 0;
            pb[k] = 0;
        }
        convertSlot(kConvertSlotA) = a;
        convertSlot(kConvertSlotB) = b;
        ok = sdkPoolConvertStock(file, major, minor, project);
        convertSlot(kConvertSlotA) = nullptr;
        convertSlot(kConvertSlotB) = nullptr;
    }
    lockPool();
    if (b) {
        sdkPoolHFree(mainHeap().ms, b);
    }
    if (a) {
        sdkPoolHFree(mainHeap().ms, a);
    }
    unlockPool();
    return ok;
}

} // extern "C"
