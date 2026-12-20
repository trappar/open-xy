/// @file
// Unified memory pool for OP-XY 1.2.1 full-memory layout: main heap (C++ new/delete),
// sample allocations and the C-library malloc all share one dlmalloc mspace under the
// main heap's mutex. Linked only when the full-memory layout option is enabled.
#include "Stock.hpp"

using opxy::u32;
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
const u32 kPoolAlignMask = 0xffffu;
const u32 kGuarantee = 21u << 20;      // 20 MiB stock main heap + 1 MiB C library floor
const u32 kStartupEnd = 0x80040000u;   // C-library allocations before main heap is ready
const u32 kScreenTo = 0x80080000u;     // Moved primary framebuffer (0x8c000000 -> 0x80080000)
const u32 kScreenBytes = 0x3c000u;
const u32 kConvertSlotA = 0x800c0000u; // Fixed 8-byte pointer pair in unused [0x800c0000, 0x80100000)
const u32 kConvertSlotB = 0x800c0004u;
const u32 kConvertCurrent = 0x914u;
const u32 kConvertSize = 0x580898u;

inline Heap& main_heap() { return *reinterpret_cast<Heap*>(kMainHeap); }
inline bool main_ready() { return *reinterpret_cast<const volatile unsigned char*>(kMainReady) != 0; }
inline void* volatile& convert_slot(u32 address) { return *reinterpret_cast<void* volatile*>(address); }

inline void* ms_malloc(void* ms, u32 n) {
    return stock<void*(void*, u32)>(OPXY_STOCK(8c048788))(ms, n);
}
inline void* ms_memalign(void* ms, u32 align, u32 n) {
    return stock<void*(void*, u32, u32)>(OPXY_STOCK(8c049060))(ms, align, n);
}
inline void ms_free(void* ms, void* p) {
    stock<void(void*, void*)>(OPXY_STOCK(8c048a26))(ms, p);
}
inline int sem_take(void* mutex, u32 wait) {
    return stock<int(void*, u32)>(OPXY_STOCK(8c03e6f4))(mutex, wait);
}
inline int queue_send(void* mutex, const void* item, u32 wait, u32 position) {
    return stock<int(void*, const void*, u32, u32)>(OPXY_STOCK(8c03e9c8))(mutex, item, wait, position);
}
inline void* rom_memcpy(void* to, const void* from, u32 n) {
    return reinterpret_cast<void* (*)(void*, const void*, u32)>(kStockMemcpy)(to, from, n);
}

inline u32 chunk_size(void* p) { return reinterpret_cast<u32*>(p)[-1] & ~7u; }
inline u32 pool_size() {
    const u32 base = reinterpret_cast<u32>(main_heap().ms) & ~kPoolAlignMask;
    const u32 end = reinterpret_cast<u32>(OPXY_STOCK(8ffff000).pointer());
    return base && base < end ? end - base : 0u;
}
inline bool is_early(void* p) { return reinterpret_cast<u32>(p) < kStartupEnd; }
inline void lock_pool() { sem_take(main_heap().mutex, ~0u); }
inline void unlock_pool() { queue_send(main_heap().mutex, nullptr, 0, 0); }

}  // namespace

extern "C" {

/// @brief Runtime accounting for the unified memory pool (diagnostic inspection).
struct PoolState {
    u32 heap_used;
    u32 sample_used;
    u32 heap_peak;
    u32 sample_peak;
    u32 refused;
    u32 c_used;
};

PoolState sdk_pool_state __asm__("sdk_pool_state");

void* sdk_pool_c_malloc_stock(u32 heap, u32 n) __asm__("sdk_pool_c_malloc_stock");
void sdk_pool_c_free_stock(u32 heap, void* p) __asm__("sdk_pool_c_free_stock");
void* sdk_pool_c_realloc_stock(u32 heap, void* p, u32 n) __asm__("sdk_pool_c_realloc_stock");
int sdk_pool_convert_stock(void* file, u32 major, u32 minor, void* project) __asm__("sdk_pool_convert_stock");

u32 sdk_pool_screen_start(u32 r0) __asm__("sdk_pool_screen_start");
void* sdk_pool_h_malloc(void* ms, u32 n) __asm__("sdk_pool_h_malloc");
void* sdk_pool_h_memalign(void* ms, u32 align, u32 n) __asm__("sdk_pool_h_memalign");
void sdk_pool_h_free(void* ms, void* p) __asm__("sdk_pool_h_free");
void* sdk_pool_s_mutex() __asm__("sdk_pool_s_mutex");
void* sdk_pool_s_mspace() __asm__("sdk_pool_s_mspace");
u32 sdk_pool_s_limit(void* ms, u32 n) __asm__("sdk_pool_s_limit");
void* sdk_pool_s_memalign(void* ms, u32 align, u32 n) __asm__("sdk_pool_s_memalign");
void sdk_pool_s_free(void* ms, void* p) __asm__("sdk_pool_s_free");
Info sdk_pool_s_info(void* ms) __asm__("sdk_pool_s_info");
u32 sdk_pool_s_capacity() __asm__("sdk_pool_s_capacity");
void* sdk_pool_c_malloc(u32 heap, u32 n) __asm__("sdk_pool_c_malloc");
void sdk_pool_c_free(u32 heap, void* p) __asm__("sdk_pool_c_free");
void* sdk_pool_c_realloc(u32 heap, void* p, u32 n) __asm__("sdk_pool_c_realloc");
int sdk_pool_convert(void* file, u32 major, u32 minor, void* project) __asm__("sdk_pool_convert");

namespace {

inline void add_heap(void* p) {
    sdk_pool_state.heap_used += chunk_size(p);
    if (sdk_pool_state.heap_used > sdk_pool_state.heap_peak) {
        sdk_pool_state.heap_peak = sdk_pool_state.heap_used;
    }
}

}  // namespace

/// @brief Copy the bootloader splash image into the moved framebuffer and clear conversion slots.
u32 sdk_pool_screen_start(u32 r0) {
    const volatile u32* from = reinterpret_cast<const volatile u32*>(OPXY_STOCK(8c000000).pointer());
    volatile u32* to = reinterpret_cast<volatile u32*>(kScreenTo);
    for (u32 k = 0; k < kScreenBytes / 4; ++k) {
        to[k] = from[k];
    }
    convert_slot(kConvertSlotA) = nullptr;
    convert_slot(kConvertSlotB) = nullptr;
    return r0;
}

/// @brief Main heap malloc wrapper (called with main heap lock held).
void* sdk_pool_h_malloc(void* ms, u32 n) {
    void* p = ms_malloc(ms, n);
    if (p) {
        add_heap(p);
    }
    return p;
}

/// @brief Main heap memalign wrapper (called with main heap lock held).
void* sdk_pool_h_memalign(void* ms, u32 align, u32 n) {
    void* p = ms_memalign(ms, align, n);
    if (p) {
        add_heap(p);
    }
    return p;
}

/// @brief Main heap free wrapper (called with main heap lock held).
void sdk_pool_h_free(void* ms, void* p) {
    if (p) {
        sdk_pool_state.heap_used -= chunk_size(p);
    }
    ms_free(ms, p);
}

/// @brief Share main heap mutex with the sample allocator.
void* sdk_pool_s_mutex() { return main_heap().mutex; }

/// @brief Share main heap dlmalloc mspace with the sample allocator.
void* sdk_pool_s_mspace() { return main_heap().ms; }

/// @brief Keep the unified pool unlimited for samples (bounded by system guarantee).
u32 sdk_pool_s_limit(void*, u32 n) { return n; }

/// @brief Allocate sample memory while preserving the system heap guarantee.
void* sdk_pool_s_memalign(void* ms, u32 align, u32 n) {
    const u32 keep = kGuarantee > sdk_pool_state.heap_used ? kGuarantee - sdk_pool_state.heap_used : 0;
    const u32 total = pool_size();
    if (n > total) {
        return nullptr;
    }
    void* probe = ms_malloc(ms, n + align + keep + 64u);
    if (!probe) {
        ++sdk_pool_state.refused;
        return nullptr;
    }
    ms_free(ms, probe);
    void* p = ms_memalign(ms, align, n);
    if (p) {
        sdk_pool_state.sample_used += chunk_size(p);
        if (sdk_pool_state.sample_used > sdk_pool_state.sample_peak) {
            sdk_pool_state.sample_peak = sdk_pool_state.sample_used;
        }
    }
    return p;
}

/// @brief Free sample memory and update sample accounting.
void sdk_pool_s_free(void* ms, void* p) {
    if (p) {
        sdk_pool_state.sample_used -= chunk_size(p);
    }
    ms_free(ms, p);
}

/// @brief Report sample-only memory usage to the OP-XY memory meter.
Info sdk_pool_s_info(void*) {
    Info info;
    for (u32 k = 0; k != 10; ++k) {
        info.fields[k] = 0;
    }
    info.fields[7] = sdk_pool_state.sample_used;
    return info;
}

/// @brief Report total sample pool capacity after reserving the system guarantee.
u32 sdk_pool_s_capacity() {
    const u32 total = pool_size();
    const u32 floor = sdk_pool_state.heap_used > kGuarantee ? sdk_pool_state.heap_used : kGuarantee;
    return total > floor ? total - floor : 0u;
}

/// @brief Route C-library malloc to the unified pool once the main heap is initialized.
void* sdk_pool_c_malloc(u32 heap, u32 n) {
    if (!main_ready()) {
        return sdk_pool_c_malloc_stock(heap, n);
    }
    lock_pool();
    void* p = sdk_pool_h_malloc(main_heap().ms, n);
    if (p) {
        sdk_pool_state.c_used += chunk_size(p);
    }
    unlock_pool();
    return p;
}

/// @brief Route C-library free to the early startup heap or unified pool.
void sdk_pool_c_free(u32 heap, void* p) {
    if (!p) {
        return;
    }
    if (is_early(p)) {
        sdk_pool_c_free_stock(heap, p);
        return;
    }
    lock_pool();
    sdk_pool_state.c_used -= chunk_size(p);
    sdk_pool_h_free(main_heap().ms, p);
    unlock_pool();
}

/// @brief Route C-library realloc to the early startup heap or unified pool.
void* sdk_pool_c_realloc(u32 heap, void* p, u32 n) {
    if (!p) {
        return sdk_pool_c_malloc(heap, n);
    }
    if (is_early(p)) {
        return sdk_pool_c_realloc_stock(heap, p, n);
    }
    if (!n) {
        sdk_pool_c_free(heap, p);
        return nullptr;
    }
    const u32 have = chunk_size(p) - 4u;
    if (n <= have) {
        return p;
    }
    void* q = sdk_pool_c_malloc(heap, n);
    if (q) {
        rom_memcpy(q, p, have);
        sdk_pool_c_free(heap, p);
    }
    return q;
}

/// @brief Allocate the two legacy project conversion buffers on demand from the unified pool.
int sdk_pool_convert(void* file, u32 major, u32 minor, void* project) {
    if (((major << 8) | minor) == kConvertCurrent) {
        return sdk_pool_convert_stock(file, major, minor, project);
    }
    lock_pool();
    void* a = sdk_pool_h_malloc(main_heap().ms, kConvertSize);
    void* b = a ? sdk_pool_h_malloc(main_heap().ms, kConvertSize) : nullptr;
    unlock_pool();
    int ok = 0;
    if (b) {
        volatile u32* pa = static_cast<volatile u32*>(a);
        volatile u32* pb = static_cast<volatile u32*>(b);
        for (u32 k = 0; k < kConvertSize / 4; ++k) {
            pa[k] = 0;
            pb[k] = 0;
        }
        convert_slot(kConvertSlotA) = a;
        convert_slot(kConvertSlotB) = b;
        ok = sdk_pool_convert_stock(file, major, minor, project);
        convert_slot(kConvertSlotA) = nullptr;
        convert_slot(kConvertSlotB) = nullptr;
    }
    lock_pool();
    if (b) {
        sdk_pool_h_free(main_heap().ms, b);
    }
    if (a) {
        sdk_pool_h_free(main_heap().ms, a);
    }
    unlock_pool();
    return ok;
}

}  // extern "C"
