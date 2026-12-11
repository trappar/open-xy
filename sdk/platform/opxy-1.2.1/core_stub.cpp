// Feasibility (open-xy#36): the boot stub of a build whose core comes from a file.
//
// The only Open-XY code in such an image (tooling/core_file.py links it on its own, at the
// top of the module reservation, below the relocated stock tables). Each processor enters it
// once, right after its file system starts: the audio role in place of its "init command
// handler" timing call (8c0b9f10), the GUI role in place of the load at 8c0b8480 that follows
// its file system's start. It reads <root>/open-xy/core.xymod (a kind-7 machine file) into
// the free top of the reservation, checks it (size, CRC-32, standard, device, stock OS, kind,
// this stub's interface), copies the core's image into place, checks every stock site of its
// PTCH section (in DDR, outside the reservation, holding its stock bytes or the new ones) and
// only then, with interrupts off, writes them and syncs the caches. A missing or refused file
// changes nothing: the OS starts as stock, without the core. Each role writes one log line,
// <root>/open-xy/core-audio.log or core-gui.log.
//
// It calls nothing in the core and no compiler helper: only stock (newlib's file calls) and
// itself. The L1 hook it keeps (11a04260, LFO engine destinations: core stores cannot write
// L1 instruction memory) enters core_stub_lfo, which goes to the core's handler when the core
// set its slot, else to the stock call the hook replaced.
// Size over speed: it runs once per boot (its CRC dominates, about 15 ms for a 140 KB core).
#pragma GCC optimize("Os")
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned char u8;

extern "C" {
void core_stub_load(u32 gui) __asm__("core_stub_load");
void core_stub_sync(u32 first, u32 end) __asm__("core_stub_sync");
u32 core_stub_cycles() __asm__("core_stub_cycles");
extern u32 core_stub_slots[1] __asm__("core_stub_slots");
extern u8 core_stub_start[] __asm__("__core_stub_start");
}

asm(R"(
    .text
    .align 2
    .global core_stub_audio
    .type core_stub_audio, STT_FUNC
core_stub_audio:
    [--SP] = RETS;
    [--SP] = R0;
    SP += -12;
    R0 = 0;
    CALL core_stub_load;
    SP += 12;
    R0 = [SP++];
    RETS = [SP++];
    P1.L = 0xe50c;
    P1.H = 0x8d5b;
    JUMP (P1);
    .size core_stub_audio, .-core_stub_audio

    .global core_stub_gui
    .type core_stub_gui, STT_FUNC
core_stub_gui:
    [--SP] = RETS;
    SP += -12;
    R0 = 1;
    CALL core_stub_load;
    SP += 12;
    RETS = [SP++];
    R0.L = 0xeb38;
    R0.H = 0x8400;
    RTS;
    .size core_stub_gui, .-core_stub_gui

    .global core_stub_lfo
    .type core_stub_lfo, STT_FUNC
core_stub_lfo:
    P1.L = core_stub_slots;
    P1.H = core_stub_slots;
    P1 = [P1];
    CC = P1 == 0;
    IF !CC JUMP 1f;
    P1.L = 0x8ec4;
    P1.H = 0x8d51;
1:  JUMP (P1);
    .size core_stub_lfo, .-core_stub_lfo

    .global core_stub_sync
    .type core_stub_sync, STT_FUNC
core_stub_sync:
    R2 = -32;
    R0 = R0 & R2;
    P0 = R0;
    P1 = R1;
    P2 = R0;
2:  FLUSH [P0++];
    CC = P0 < P1 (IU);
    IF CC JUMP 2b;
    SSYNC;
3:  IFLUSH [P2++];
    CC = P2 < P1 (IU);
    IF CC JUMP 3b;
    SSYNC;
    CSYNC;
    RTS;
    .size core_stub_sync, .-core_stub_sync

    .global core_stub_cycles
    .type core_stub_cycles, STT_FUNC
core_stub_cycles:
    R0 = CYCLES;
    RTS;
    .size core_stub_cycles, .-core_stub_cycles
)");

u32 core_stub_slots[1];

namespace {
typedef void File;
template <class F> F* stock(u32 address) { return reinterpret_cast<F*>(address); }
File* file_open(const char* path, const char* mode) { return stock<File*(const char*, const char*)>(0x8fed0348)(path, mode); }
u32 file_read(void* data, u32 count, File* f) { return stock<u32(void*, u32, u32, File*)>(0x8fed05bc)(data, 1, count, f); }
u32 file_write(const void* data, u32 count, File* f) { return stock<u32(const void*, u32, u32, File*)>(0x8fed0780)(data, 1, count, f); }
void file_close(File* f) { stock<int(File*)>(0x8fed00ae)(f); }

const u32 kStubAbi = 1, kKindCore = 7, kStockOs = 0x00010201, kStage = 0x100000;
const u32 kReservedStart = 0x8d2d0380, kReservedEnd = 0x8d4d0380, kDdr = 0x80000000u, kDdrEnd = 0x90000000u;
// The stub's own sites: a core's edits never reach them.
const u32 kOwn[2] = {0x8c0b9f10, 0x8c0b8480};

u32 get32(const u8* p) { return p[0] | p[1] << 8 | p[2] << 16 | static_cast<u32>(p[3]) << 24; }
u32 get16(const u8* p) { return p[0] | p[1] << 8; }
bool tag(const u8* p, const char* t) { return p[0] == t[0] && p[1] == t[1] && p[2] == t[2] && p[3] == t[3]; }
u8* at(u32 address) { return reinterpret_cast<u8*>(address); }
u32 crc_byte(u32 crc, u32 byte) {
    crc ^= byte;
    for (u32 k = 0; k < 8; ++k) crc = crc >> 1 ^ (0xedb88320u & (0u - (crc & 1)));
    return crc;
}
u32 stage() { return reinterpret_cast<u32>(core_stub_start) - kStage; }

struct Result {
    u32 reason, bytes, image, address, edits, already, read, check, place, apply;
};
Result result;
char line[192];
__attribute__((noinline)) u32 put(u32 n, const char* s) {
    while (*s && n < sizeof line - 1) line[n++] = *s++;
    return n;
}
__attribute__((noinline)) u32 hex(u32 n, const char* label, u32 v) {
    n = put(n, label);
    for (int shift = 28; shift >= 0 && n < sizeof line - 1; shift -= 4) line[n++] = "0123456789abcdef"[v >> shift & 15];
    return n;
}

// 0 loaded; else why not (the loader's reasons where they mean the same).
__attribute__((noinline)) u32 load() {
    u32 t = core_stub_cycles();
    File* f = file_open("/yaffs2/open-xy/core.xymod", "rb");
    if (!f) return 1;
    u8* file = at(stage());
    u32 n = file_read(file, 64, f);
    if (n == 64 && tag(file, "XYMD") && get32(file + 8) <= kStage && get32(file + 8) > 64)
        n += file_read(file + 64, get32(file + 8) - 64, f);
    file_close(f);
    result.bytes = n;
    result.read = core_stub_cycles() - t;
    t = core_stub_cycles();
    if (n < 64 || !tag(file, "XYMD")) return 2;
    if (get32(file + 8) != n) return 3;
    u32 crc = 0xffffffffu;
    for (u32 i = 0; i < n; ++i) crc = crc_byte(crc, i >= 12 && i < 16 ? 0 : file[i]);
    if (~crc != get32(file + 12)) return 4;
    if (get16(file + 4) != 3) return 5;
    if (!tag(file + 20, "OPXY")) return 8;
    if (get32(file + 24) != kStockOs) return 9;
    if (get32(file + 28) != kKindCore) return 10;
    const u32 sections = get32(file + 56), table = get32(file + 60);
    if (table > n || sections > (n - table) / 16) return 12;
    const u8 *core = nullptr, *edits = nullptr;
    u32 core_bytes = 0, edits_bytes = 0;
    for (u32 k = 0; k < sections; ++k) {
        const u8* row = file + table + 16 * k;
        const u32 offset = get32(row + 4), bytes = get32(row + 8), word = get32(row + 12);
        if (offset > n || bytes > n - offset) return 12;
        if (tag(row, "CORE") && (word >> 8 & 255) == 1) core = file + offset, core_bytes = bytes;
        else if (tag(row, "PTCH") && (word >> 8 & 255) == 1) edits = file + offset, edits_bytes = bytes;
        else if (word >> 16 & 1 && !tag(row, "IDNT")) return 21;
    }
    // CORE 1.0: this stub's interface, the image's address and bytes, the slot count, the
    // slots (0 or an address in the image), the image.
    if (!core || !edits || core_bytes < 16 || edits_bytes < 4) return 12;
    if (get32(core) != kStubAbi) return 6;
    const u32 address = get32(core + 4), image = get32(core + 8), slots = get32(core + 12);
    if (slots != 1 || core_bytes != 16 + 4 * slots + image) return 13;
    if (address < kReservedStart || address & 3 || image > stage() - address) return 13;
    for (u32 s = 0; s < slots; ++s) {
        const u32 v = get32(core + 16 + 4 * s);
        if (v && (v < address || v >= address + image)) return 13;
    }
    result.address = address;
    result.image = image;
    // PTCH 1.0 (tooling/runtime_patch.py): every site checked before anything is written.
    const u32 count = get32(edits);
    const u8* p = edits + 4;
    for (u32 e = 0; e < count; ++e) {
        if (p + 8 > edits + edits_bytes) return 12;
        const u32 site = get32(p), length = get16(p + 4), step = (8 + 2 * length + 3) & ~3u;
        if (!length || length > 64 || p + step > edits + edits_bytes) return 12;
        if (site < kDdr || site > kDdrEnd - length) return 13;
        if (site + length > kReservedStart && site < kReservedEnd) return 13;
        for (u32 o = 0; o < 2; ++o)
            if (site < kOwn[o] + 8 && kOwn[o] < site + length) return 13;
        bool stock = true, done = true;
        for (u32 i = 0; i < length; ++i) {
            stock = stock && at(site)[i] == p[8 + i];
            done = done && at(site)[i] == p[8 + length + i];
        }
        if (!stock && !done) return 22;
        result.already += done;
        p += step;
    }
    result.edits = count;
    result.check = core_stub_cycles() - t;
    // The image, into place, written back and fetched fresh.
    t = core_stub_cycles();
    const u8* from = core + 16 + 4 * slots;
    for (u32 i = 0; i < image; ++i) at(address)[i] = from[i];
    core_stub_sync(address, address + image);
    result.place = core_stub_cycles() - t;
    // The edits, with interrupts off (one core: nothing here runs the sites meanwhile).
    t = core_stub_cycles();
    u32 mask;
    asm volatile("CLI %0;" : "=d"(mask) : : "memory");
    p = edits + 4;
    for (u32 e = 0; e < count; ++e) {
        const u32 site = get32(p), length = get16(p + 4);
        for (u32 i = 0; i < length; ++i) at(site)[i] = p[8 + length + i];
        core_stub_sync(site, site + length);
        p += (8 + 2 * length + 3) & ~3u;
    }
    for (u32 s = 0; s < slots; ++s) core_stub_slots[s] = get32(core + 16 + 4 * s);
    asm volatile("SSYNC; STI %0;" : : "d"(mask) : "memory");
    result.apply = core_stub_cycles() - t;
    return 0;
}
}  // namespace

void core_stub_load(u32 gui) {
    result.reason = load();
    // The staging copy is free memory again (the loadable area's top), as at boot.
    for (u32 i = 0; i < kStage; i += 4) *reinterpret_cast<u32*>(stage() + i) = 0;
    u32 n = put(0, gui ? "core gui" : "core audio");
    n = hex(n, " reason=", result.reason);
    n = hex(n, " file=", result.bytes);
    n = hex(n, " image=", result.image);
    n = hex(n, " at=", result.address);
    n = hex(n, " edits=", result.edits);
    n = hex(n, " already=", result.already);
    n = hex(n, " read-cycles=", result.read);
    n = hex(n, " check-cycles=", result.check);
    n = hex(n, " place-cycles=", result.place);
    n = hex(n, " apply-cycles=", result.apply);
    line[n++] = '\n';
    File* f = file_open(gui ? "/yaffs2/open-xy/core-gui.log" : "/yaffs2/open-xy/core-audio.log", "wb");
    if (f) {
        file_write(line, n, f);
        file_close(f);
    }
}
