// Explicit diagnostic command only; no callbacks added to the audio path. The runs
// come from the selected machines' records (machine_record.hpp), in their order; in a
// build with --loadable-preload, each loaded synth's standard run follows, in the order of
// machines.txt; with two or more synths, the mixed workload comes last.
#include <opxy/audio.hpp>
#include "stock.hpp"
#include "benchmark.hpp"
#include "machine_record.hpp"
using namespace opxy;
using namespace opxy::platform;

extern "C" {
void sdk_benchmark_run() __asm__("sdk_benchmark_run");
// While set, the synth whose engine ID is sdk_benchmark_engine renders with these
// controls (voice.cpp.in); other machines' voices keep their own. The diagnostic runs
// with playback stopped (docs/profiling.md), so no track of that synth is sounding.
const i32* volatile sdk_benchmark_parameters __asm__("sdk_benchmark_parameters") = nullptr;
const char* volatile sdk_benchmark_engine __asm__("sdk_benchmark_engine") = nullptr;
int (*volatile sdk_benchmark_loaded)(u32, const char**, u32*, void* (**)(u32)) = nullptr;
}

namespace {
struct Test { u32 engine; const char* name; u32 setup; u32 parameter; };
typedef void* (*Factory)(u32);
using opxy::benchmark::Run;
using opxy::benchmark::Setting;
using opxy::platform::MachineRecord;
// A build with --sweep: after a synth's standard run (its record's first), one run per
// setting, each control in turn through its positions with the others at their defaults
// (tooling/benchmark.py sweep), then one with every control at the position that ran
// heaviest. A record without defaults has no settings.
const MachineRecord& record(u32 i) { return *sdk_machine_records[i]; }
// The whole-voice timing record (metric 5) a stock run leaves behind until the next
// one clears it: total cycles (high and low words) over the blocks it timed. Its
// average per block is what the run's report encodes, so the host ranks the same way.
// Stock's timing record for a metric: words 4-10 hold maximum, minimum, total and blocks.
volatile u32* timing_record(u32 metric) { return at<volatile u32>(0x08034f3c + 0x2c * metric); }
u32 whole_voice_average() {
    volatile u32* record = timing_record(5);
    const u32 count = record[10];
    if (!count) return 0;
    if (record[9]) return 0xffffffffu;  // beyond 2^32 cycles: heavier than any that fit
    return record[8] / count;
}
// 0x8d57c848: stock benchmark-one(controller, record, index, total).
// It sets knobs 0..3 to midpoint, holds note 60/velocity 127 for 1000
// 64-sample blocks, releases for 500, and emits one 120-byte report.
void run(const Test* test, u32 index, u32 total) {
    stock<void(void*, const Test*, u32, u32)>(0x8d57c848)(at<void>(0x84c696fc), test, index, total);
}
// A loaded synth's slot, from the runtime (benchmark.hpp sdk_benchmark_loaded): 0 past the
// last one, 1 measurable now, 2 not.
int loaded(u32 slot, const char** id, u32* engine, Factory* factory) {
    int (*const lookup)(u32, const char**, u32*, Factory*) = sdk_benchmark_loaded;
    return lookup ? lookup(slot, id, engine, factory) : 0;
}
// The mixed workload (tooling/benchmark.py mix_case): the first kMixParts synths, the
// built-in ones in record order and then the loaded ones, kMixNotes notes each, held for
// the whole run. The whole goes to record kMixMetric, each machine's share to
// kMixFirstMetric + its place.
const u32 kMixParts = 5, kMixNotes = 2, kMixMetric = 3, kMixFirstMetric = 10, kMixFirstIndex = 192;
// Phase increments, as stock fills them for a voice it renders (stock.hpp kPitchIncrements):
// A4 and E5 at 44.1 kHz, the A4 the host estimate plays.
const u32 kMixPitch[kMixNotes] = {42852281u, 64205876u};
// The mix's synths: each one's factory, null for one that can't be measured now. Returns
// how many there are.
u32 mix_parts(Factory (&factories)[kMixParts]) {
    u32 parts = 0;
    for (u32 r = 0; r < sdk_machine_record_count && parts < kMixParts; ++r) {
        const MachineRecord& m = record(r);
        if (!m.run_count || !m.runs[0].factory) continue;
        factories[parts++] = m.runs[0].ready() == 1 ? m.runs[0].factory : nullptr;
    }
    for (u32 slot = 0; parts < kMixParts; ++slot) {
        const char* id = nullptr;
        u32 engine = 0;
        Factory factory = nullptr;
        const int found = loaded(slot, &id, &engine, &factory);
        if (!found) break;
        factories[parts++] = found == 1 ? factory : nullptr;
    }
    return parts;
}
}

namespace opxy { namespace benchmark {
void* allocate(u32 bytes) {
    if (!bytes || bytes > 4u * 1024u * 1024u) return nullptr;
    const u32 heap = 0x08036aa4;
    stock<void(u32, i32)>(0x8c03e6f4)(word(heap), -1);
    void* block = stock<void*(u32, u32)>(0x8c048788)(word(heap + 4), bytes);
    stock<void(u32, u32, u32, u32)>(0x8c03e9c8)(word(heap), 0, 0, 0);
    return block;
}
void release(void* block) { stock<void(void*)>(0x8d4d2910)(block); }
}}

// Existing diagnostics own these local timing records during command 0xc8.
// Publish the isolated callback at its declared metric; never label it as a
// whole stock voice. An inactive/failed fixture emits zero and the host refuses it.
static void publish(u32 metric, const opxy::benchmark::Stats& value) {
    volatile u32* record = timing_record(metric);
    record[4] = value.maximum; record[5] = 0;
    record[6] = value.minimum; record[7] = 0;
    record[8] = value.total_low; record[9] = value.total_high;
    record[10] = value.count;
}
static void callback_report(const Run& machine) {
    const opxy::benchmark::Stats value = machine.run ? machine.run(machine.argument) : machine.callback();
    stock<void()>(0x8c0c7908)();
    if (value.audible && value.count == opxy::benchmark::blocks) publish(machine.metric, value);
    stock<void(u32)>(0x8c0c796c)(opxy::benchmark::blocks);
}

// The mixed workload: each part's factory gives kMixNotes voices (indices from
// kMixFirstIndex, which stock leaves alone while playback is stopped), each started, then
// all rendered once per block for 1,500 blocks with controls at midpoint and the phase
// increments of its note, as stock renders a sounding voice; the notes are held throughout.
// A block's time is every voice's render, with interrupts masked; each machine's share
// goes to its own record. Stock's envelope, filter and mixing are not included. A part
// that can't be measured now leaves the run empty, which the host refuses.
typedef int (*Method)(void*, u32, u32);
typedef int (*Render)(void*, i32*, const i32*);
static const void* const* methods(void* object) { return *static_cast<const void* const* const*>(object); }
static opxy::benchmark::Stats mix_run(const Factory (&factories)[kMixParts], u32 parts,
                                      opxy::benchmark::Stats (&each)[kMixParts]) {
    using opxy::benchmark::Stats;
    Stats total = {};
    for (u32 p = 0; p < parts; ++p)
        if (!factories[p]) return total;
    void* voices[kMixParts][kMixNotes] = {};
    for (u32 p = 0; p < parts; ++p) {
        each[p] = Stats{};
        for (u32 n = 0; n < kMixNotes; ++n) {
            void* voice = factories[p](kMixFirstIndex + p * kMixNotes + n);
            voices[p][n] = voice;
            reinterpret_cast<Method>(const_cast<void*>(methods(voice)[4]))(voice, 0, 0);
        }
    }
    static const i32 controls[8] = {0x40000000, 0x40000000, 0x40000000, 0x40000000,
                                    0x40000000, 0x40000000, 0x40000000, 0x40000000};
    static i32 output[2 * opxy::block_frames];
    volatile u32* pitch = at<volatile u32>(kPitchIncrements);
    for (u32 block = 0; block < opxy::benchmark::blocks; ++block) {
        opxy::benchmark::Masked masked;
        u32 spent = 0;
        for (u32 p = 0; p < parts; ++p) {
            u32 share = 0;
            for (u32 n = 0; n < kMixNotes; ++n) {
                for (u32 i = 0; i < opxy::block_frames; ++i) pitch[i] = kMixPitch[n];
                void* voice = voices[p][n];
                const Render render = reinterpret_cast<Render>(const_cast<void*>(methods(voice)[2]));
                const u32 start = opxy::benchmark::cycles();
                render(voice, output, controls);
                share += opxy::benchmark::cycles() - start;
                total.observe(output, opxy::block_frames);
            }
            each[p].add(share);
            spent += share;
        }
        total.add(spent);
    }
    for (u32 p = 0; p < parts; ++p)
        for (u32 n = 0; n < kMixNotes; ++n)
            reinterpret_cast<Method>(const_cast<void*>(methods(voices[p][n])[0]))(voices[p][n], 0, 0);
    return total;
}
static void mix_report(const Factory (&factories)[kMixParts], u32 parts) {
    static opxy::benchmark::Stats each[kMixParts];
    const opxy::benchmark::Stats total = mix_run(factories, parts, each);
    stock<void()>(0x8c0c7908)();
    if (total.audible && total.count == opxy::benchmark::blocks) {
        publish(kMixMetric, total);
        for (u32 p = 0; p < parts; ++p) publish(kMixFirstMetric + p, each[p]);
    }
    stock<void(u32)>(0x8c0c796c)(opxy::benchmark::blocks);
}

void sdk_benchmark_run() {
    Factory factories[kMixParts] = {};
    const bool mixed = mix_parts(factories) >= 2;  // the mixed run always reports
    u32 total = 9 + mixed;
    for (u32 slot = 0;; ++slot) {
        const int found = loaded(slot, nullptr, nullptr, nullptr);
        if (!found) break;
        total += found == 1;
    }
    for (u32 r = 0; r < sdk_machine_record_count; ++r) {
        const MachineRecord& m = record(r);
        for (u32 i = 0; i < m.run_count; ++i) {
            if (m.runs[i].ready() != 1) continue;
            ++total;
            if (i == 0 && m.defaults) total += m.setting_count + 1;  // and the heaviest positions together
        }
    }
    for (u32 i = 0; i < 9; ++i) run(at<const Test>(0x8409f3b4) + i, i, total);
    u32 index = 9;
    for (u32 r = 0; r < sdk_machine_record_count; ++r) {
        const MachineRecord& m = record(r);
        for (u32 i = 0; i < m.run_count; ++i) {
            const Run& machine = m.runs[i];
            // Recheck actual ownership after stock setup; never benchmark a foreign or
            // failed registration.
            if (machine.ready() != 1) continue;
            if (machine.callback || machine.run) { callback_report(machine); ++index; continue; }
            const Test test = {static_cast<u32>(reinterpret_cast<Address>(machine.id)),
                               machine.name, 19, 0x40000000};
            run(&test, index++, total);
            // Each control's heaviest setting: the first of equal totals, as the host
            // reads the reports (tooling/benchmark.py combined_positions).
            if (i != 0 || !m.defaults) continue;
            const Setting* heaviest[8] = {};
            u32 most[8] = {};
            // Stock's run renders every block before it returns; static storage keeps the
            // controls valid for any voice that reads them, whatever its timing.
            static i32 controls[8];
            sdk_benchmark_engine = machine.id;
            for (u32 s = 0; s < m.setting_count; ++s) {
                const Setting& setting = m.settings[s];
                for (u32 c = 0; c < 8; ++c) controls[c] = m.defaults[c];
                controls[setting.control] = setting.value;
                sdk_benchmark_parameters = controls;
                run(&test, index++, total);
                sdk_benchmark_parameters = nullptr;
                const u32 spent = whole_voice_average();
                if (!heaviest[setting.control] || spent > most[setting.control]) {
                    heaviest[setting.control] = &setting;
                    most[setting.control] = spent;
                }
            }
            // Every swept control at its heaviest position; the others keep their defaults.
            for (u32 c = 0; c < 8; ++c) controls[c] = heaviest[c] ? heaviest[c]->value : m.defaults[c];
            sdk_benchmark_parameters = controls;
            run(&test, index++, total);
            sdk_benchmark_parameters = nullptr;
            sdk_benchmark_engine = nullptr;
        }
    }
    // Each loaded synth's standard run: its file has no sweep. The runtime rechecks that
    // its slot registered and its part is resident; never a foreign or failed one.
    for (u32 slot = 0;; ++slot) {
        const char* id = nullptr;
        u32 engine = 0;
        Factory factory = nullptr;
        const int found = loaded(slot, &id, &engine, &factory);
        if (!found) break;
        if (found != 1) continue;
        const Test test = {engine, id, 19, 0x40000000};
        run(&test, index++, total);
    }
    // The mix's parts, rechecked after every other run.
    if (mixed) mix_report(factories, mix_parts(factories));
}
