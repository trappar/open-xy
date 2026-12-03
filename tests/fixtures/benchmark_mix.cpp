// The diagnostic runner with a built-in synth and a loaded one (a build with
// --loadable-preload): the loaded synth's run takes its ID and engine number from the
// runtime's slot, and the mixed run renders both machines' voices together, each share in
// its record.
#include <cstdlib>
#include <cstring>
#include <benchmark.cpp>

namespace {
Test stock_tests[9];
unsigned calls, resident = 1, hooked, starts, destroys, renders[2], made[2];
void need(bool value) { if (!value) std::abort(); }
u32 records[35][11], resets, exports, clock_value, pitch[64];
void reset_records() { ++resets; std::memset(records, 0, sizeof(records)); }
void export_records(u32 blocks) { need(blocks == 1500); ++exports; }
void benchmark_one(void* controller, const Test* test, u32 index, u32 total) {
    need(controller == reinterpret_cast<void*>(0x84c696fc));
    // Stock's nine, the built-in synth, then with the runtime's hook the loaded one and the mix.
    need(index == calls && total == 9 + 1 + (hooked ? resident + 1 : 0));
    if (calls == 9) need(std::strcmp(test->name, "unfamiliar") == 0);
    if (calls == 10) need(std::strcmp(test->name, "filed") == 0 && test->engine == 77 && test->setup == 19);
    ++calls;
}
// A voice of machine 0 (built in) or 1 (loaded): destroy, render and start, as stock calls them.
struct Voice { const void* const* vtable; u32 machine; };
int destroy(void*, u32, u32) { ++destroys; return 0; }
int start(void*, u32, u32) { ++starts; return 0; }
int render(void* self, i32* output, const i32* parameters) {
    const u32 machine = static_cast<Voice*>(self)->machine;
    ++renders[machine];
    need(parameters[0] == 0x40000000 && parameters[7] == 0x40000000);
    need(pitch[0] == 42852281u || pitch[0] == 64205876u);
    clock_value += machine ? 300 : 100;  // the loaded machine is the heavier
    for (u32 i = 0; i < 64; ++i) output[i] = 1;
    return 0;
}
const void* const table[11] = {reinterpret_cast<const void*>(&destroy), reinterpret_cast<const void*>(&destroy),
                               reinterpret_cast<const void*>(&render), nullptr, reinterpret_cast<const void*>(&start)};
Voice voices[2][256];
void* make(u32 machine, u32 index) {
    need(index >= 192 && index < 196);
    ++made[machine];
    voices[machine][index] = Voice{table, machine};
    return &voices[machine][index];
}
// The runtime's one slot (loadable.cpp.in benchmark_slot): measurable only while resident.
void* filed_factory(u32 index) { return make(1, index); }
int filed_slot(u32 slot, const char** id, u32* engine, void* (**factory)(u32)) {
    if (slot) return 0;
    if (!resident) return 2;
    if (id) *id = "filed";
    if (engine) *engine = 77;
    if (factory) *factory = filed_factory;
    return 1;
}
}

extern "C" {
const char unfamiliar_engine_id[] = "engine";
int unfamiliar_ready() { return 1; }
void* unfamiliar_factory(u32 index) { return make(0, index); }
opxy::u32 sdk_benchmark_cycles() { return clock_value; }
}

// The built-in synth's record and its standard run, which names its factory for the mix.
static const Run unfamiliar_runs[] = {{"unfamiliar", unfamiliar_engine_id, unfamiliar_ready, nullptr, 5, nullptr, 0,
                                       unfamiliar_factory}};
static const MachineRecord unfamiliar_record = {
    opxy::platform::machine_kind::kSynth, nullptr, nullptr, unfamiliar_ready, nullptr, nullptr, unfamiliar_engine_id,
    nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
    nullptr,
    unfamiliar_runs, 1};
const MachineRecord* const sdk_machine_records[] = {&unfamiliar_record};
const u32 sdk_machine_record_count = 1;

namespace opxy { namespace platform {
Address host_stock_address(Address address) {
    if (address == 0x8c0c7908) return reinterpret_cast<Address>(reset_records);
    if (address == 0x8c0c796c) return reinterpret_cast<Address>(export_records);
    if (address >= 0x08034f3c && address < 0x08034f3c + sizeof(records))
        return reinterpret_cast<Address>(records) + address - 0x08034f3c;
    if (address == 0x8409f3b4) return reinterpret_cast<Address>(stock_tests);
    if (address == 0x8d57c848) return reinterpret_cast<Address>(benchmark_one);
    if (address == kPitchIncrements) return reinterpret_cast<Address>(pitch);
    need(address == 0x84c696fc);
    return address;
}
}}

int main() {
    // Without the runtime's hook (no preloading build): the built-in synth alone, no mix.
    sdk_benchmark_run();
    need(calls == 10 && resets == 0 && made[0] == 0);
    calls = 0; hooked = 1;
    sdk_benchmark_loaded = filed_slot;
    sdk_benchmark_run();
    need(calls == 11 && resets == 1 && exports == 1);
    need(made[0] == 2 && made[1] == 2 && starts == 4 && destroys == 4);
    need(renders[0] == 3000 && renders[1] == 3000);
    // The whole (record 3) and each machine's share (records 10 and 11), per block.
    need(records[3][10] == 1500 && records[3][4] == 800 && records[3][6] == 800 && records[3][8] == 1500u * 800u);
    need(records[10][10] == 1500 && records[10][4] == 200 && records[11][4] == 600);
    need(records[5][10] == 0 && records[12][10] == 0);
    // Not resident: no run for it, and the mixed run reports nothing, which the host refuses.
    calls = 0; resident = 0;
    sdk_benchmark_run();
    need(calls == 10 && resets == 2 && exports == 2 && records[3][10] == 0 && records[10][10] == 0);
}
