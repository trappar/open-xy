# Loading machines from disk: what I learned

From Jeff (trappar), for the Open-XY maintainers.

In November 2026 I built run-time loading of synths on my fork: a synth is
built into its own file, `<id>.xymod`, and a base firmware that was built without knowing
anything about it loads that file from disk. I'm writing this because you're starting to look
at dynamic loading yourselves. Everything here is meant to help your design: what worked on
my OP-XY, what didn't, what surprised me, and the numbers I measured. If upstream ends up
with a loader, I'd much rather build XY Forever's mod loading on yours than keep my own, and
the last section says what XY Forever would need from it.

The format and the base contract are in [the standard](loadable-standard.md); how the loader
behaves, its logs and its reason codes are in [loadable.md](loadable.md); the runtime is
[`loadable.cpp.in`](../sdk/platform/opxy-1.2.1/loadable.cpp.in), with
[`tooling/loadable.py`](../tooling/loadable.py) as the host reference (packer, reference
loader, arena simulation); profiling of loaded synths is in [profiling.md](profiling.md#loaded-machines-and-the-mixed-run).
I won't repeat those here. Every measurement below is from my one OP-XY on stock OS 1.2.1,
unless I say otherwise.

To share this, I moved the loader and its profiling onto current upstream staging. The
measurements come from my original builds on my device. The moved build passes the test
suite and builds firmware, but I haven't run it on a device yet.

## 1. Summary

**Works on my device:**

- A synth's audio code, its parameter descriptor and its own display code all come from its
  file. The base holds nothing per loaded machine on either processor: no unit, row, string
  or symbol.
- The audio role (processor A) registers every enabled machine at boot from a few KB of each
  file, and places a machine only when a track uses it. Loads run in a stock background job,
  and unused machines are released least recently used first. In a test with the arena capped
  at 768 KiB, machines loaded and were evicted to make room, with no clicks or dropouts.
- The GUI role (processor B) draws each machine's own animated page from the file's GUI part,
  or a generic page (name, status line, every parameter's label and value) when the file has
  none.
- A machine that is missing, damaged, too big or turned off stays
  registered with its engine number. Its track keeps the machine, and the page says
  `<id>: <reason>`. A project saved meanwhile keeps the machine.
- Shared state as a request block: macroosc (128 KiB of shared state) loaded on my device
  with its source unchanged. The current upstream macroosc imports `___muldi3`, which isn't
  in the export table (ABI 1.0), so it's refused until that export is added.
- A profiling build measures loaded synths next to built-in ones, plus a mixed workload of
  several synths playing together.

**Doesn't work, or isn't done:**

- A loaded synth still costs more CPU than the same synth built in. Bloom was about 4.4%
  dearer on average and 5 to 6% on its peak. I found the most likely cause and changed it,
  but I haven't measured the change yet ([section 4](#4-performance)).
- Synths with track control, Shift rows or hidden pages are refused. Effects, sample engines,
  drum kits and note players don't load at all.
- Files still contain stock OS addresses inside the SDK's voice adapter, so a file is tied to
  OS 1.2.1. The stock-address-free design in the standard (a generic adapter in the runtime,
  exports only) isn't built.
- No hot-code marking, no L1 or L2 placement, no folder scan, no named imports, no safe mode,
  no heap use. All of these are designed or researched, none is built.
- The manager side (writing a file's content, `CONT`, to the device) is designed, not built.
  My tests installed content with the test image.

## 2. Architecture in brief

- **Two roles, two copies.** The GUI and audio roles are two processors that share no memory.
  Each runs the same module at the same addresses in its own RAM. A loader has to load on both
  sides, and each side loads only the part it runs. Section 2 of [the standard](loadable-standard.md#2-the-file)
  has the file layout.
- **Memory.** A machine goes into the *loadable area*: the module region minus the base
  module. The runtime itself is about 40 KB of code and 63 KB of state: a 16 KiB RAM log,
  7 KiB of voice proxies, 16.5 KiB of generic pages, 4 KiB of parameter names and tables. In
  one 7-machine test the audio area was 1.89 MB, of which the machines took 924 KB.
- **Audio role.** At its synth initializer, after the built-in engines register, it reads the
  index (`machines.txt`) and the prefix of each enabled file (header, section table, `IDNT`,
  `DESC`, `REQS`, `NEED`, the `AUDP` header). It checks each section against its CRC in
  `SUMS` and registers a record whose factory is a generic slot's. It places nothing. When a
  track names a machine that isn't resident, a background job streams the file into a
  first-fit arena.
- **GUI role.** At `sdk_startup_screen` it reads only the sections it uses. It keeps the
  descriptor, places the GUI part (the machine's display unit) and its display state, and
  registers the page, record, synth control row, LFO row and companion row. It places by bump
  allocation and frees nothing until restart. A part page costs 4 to 12 KB per machine on
  that role.
- **Index.** `machines.txt` holds `<id> <engine> <page> on|off`, one line per machine ever
  enabled, written by a manager. Numbers are held for good: an `off` line keeps its numbers
  and its slot. There are 32 slots, because the audio role's telemetry word names a slot in 5
  bits.
- **Binding.** Parts are linked twice, 0x12340 apart, keeping relocations. Every changed byte
  must match a relocation and becomes a fix-up: a word, a low or high half, or a 24-bit
  `CALL`/`JUMP.L`. A fix-up's base is the part itself, an import, or a request block. Imports
  are ordinals into the runtime's export table (ABI 1.0: `___udivsi3`, `___umodsi3`,
  `___divsi3`, `___modsi3`, `_memset`, `_memcpy`, `sdk_voice_ticks`).

## 3. Findings and lessons

### Stock behaviours that bit me

- **The roles share no memory, not even through cache maintenance.** My first experiment
  loaded a fixed-address body on the GUI role and played nothing. Writing the factory pointer
  to its own cache line and flushing it didn't help either: the audio role's view never
  changed. Your ABI docs say this ("GUI and audio share no memory"). I learned it the hard way,
  and it shapes everything: each role reads files itself, and the audio role must load
  without the GUI's help.
- **Stock's track query asserts while a project is being deserialized.** A status scan of
  the tracks from my project-load hook crashed the device (it went through stock's
  track-engine getter). Only the GUI frame scans tracks now. Don't call stock's track queries
  from inside project load.
- **Stock's boot preset scan runs before `sdk_startup_screen`.** It asks whether each engine
  is installed before the GUI role has registered anything. My first GUI-registration build
  showed no loaded machine in the instrument browser: their factory presets, and with them
  their folders, were hidden. The log line `preset-check slots=8 registered=0` showed it. The
  answer now comes from the index alone, for every `on` line, read on first ask.
- **Stock's page constructor asserts on an occupied page slot.** To swap a part page for the
  failure page in place, I construct with ID 0 and then give the page its number back.
- **Opening a log with `ab` rewrote it in place.** I keep logs in RAM (at most 16 KiB) and
  rewrite them whole.
- **The telemetry table keeps only the last word sent.** The audio role sent its per-slot boot
  words back to back, so the GUI saw only the last slot's, and a failed slot that wasn't last
  went unnoticed until playing rotated the words. Now a word that changes a slot's reason is
  sent at once and held for about 100 ms, and the other slots' words take turns by time
  (about every 100 ms), not by call count. A real per-slot channel would be cleaner.
- **Engines above 32 come back as Prism after stock saves.** On one first boot after a test
  image, tracks 1 to 4 reached the audio role as engine 18 (Prism): exactly the tracks whose
  engines are above 32, the built-in fm2op's 34 included. The workspace had been saved by
  stock, which opens every engine above 32 as Prism and keeps that, so the companion no
  longer matched. Reopening the project gave the right engines. The GUI log now says what the
  companion reader made of each load (`companion=none|ignored|stale|other|applied`).
- **The audio role learns an engine change from message `0xa0`.** I read this from the stock
  listing and confirmed it with a logging-only probe. B sends `0xa0` (track, number, extra)
  when a track's engine changes, filtered by a 16-entry cache. A handles it in `8d5b1304`,
  which calls the engine setter `8d50e740` at `8d5b1324`. A project load sends all 16 tracks
  (tracks 9 to 16 leave A's table at `0x11b01d48` unchanged). Both handlers ran on stock
  message tasks, never on the audio thread. The second caller, `8d57c87a` (an offline render
  of track 0), never fired in my tests.
- **The engine change can arrive late.** In my on-demand tests, a machine that didn't fit was
  reported only when its track played: the audio role heard about the change then. So the
  "does not fit" page shows up at the first note, not at the edit. Showing it at the edit
  would need the GUI to prompt the audio role to load. I didn't build that.
- **`bg_worker` is a good place to load.** Stock's background job queue (`8d4dd728`, the task
  at priority 1, 8 KiB stack) already serves A's sample-cache jobs, which open files with
  newlib `fopen`. My job ran with no wait (`waited-ms=0`). Reading choir's 425 KB file there
  took 31 to 37 ms and its CRC about 20 ms. With a karplus note held during the read, the
  longest gap between its renders was 1.45 ms, about one block.
- **Switching a track's machine while it plays cuts the sounding voice.** The track stayed
  silent until I played a new note. This was with logging only, so it's probably stock's
  behaviour, but I didn't compare it with built-in synths.
- **Pattern switches: untested.** The log showed no engine messages at pattern switches,
  which fits engines being per track, but I didn't confirm it.

### Load speed

| What (audio role unless noted) | Measured |
| --- | --- |
| First experiment, a fixed-address body, sift, 10 KB | 10 ms |
| Relocatable bodies (format 2), five synths, at boot | 9 to 20 ms each |
| Format 3, six synths, at boot | 10 to 87 ms each |
| Choir, before and after a table CRC, word-wise copies and clears, cache sync over code only | 226 ms, then 68 ms |
| Macroosc, same change | 98 ms, then 26 ms |
| Ten machines, after the change | about 250 ms in all |
| On demand, choir and vader | 56 ms and 33 ms (59 and 34 in an earlier run of the same image) |
| Profiling preload, bloom and fm2op | 10 ms and 4 ms |
| GUI role, reading whole files, 7 machines | 312 ms |
| GUI role, reading only its sections (`SUMS`), 11 machines | 3 to 12 KB each, 17 ms in all |

After the speed-up, reading takes about 45% of a load, the CRC about 40%, placing about 14%,
and the cache sync very little. The original loader computed the CRC bit by bit and copied a
byte at a time. Those were the big wins. Reading is now the floor.

### On-demand loading and the arena

With the audio arena capped at 768 KiB and 11 machines registered:

- Opening a project loaded choir and vader. Crease then failed with "does not fit in memory":
  308 KB needed, 192 KB free.
- Switching track 1 to sift released choir (unused for 4.5 s) and loaded crease into its
  space. Both tracks played.
- Switching back to choir failed (408 KB needed, 272 KB free) and released nothing, because a
  trial on a copy of the arena showed that releasing wouldn't make room.
- Switching away and back without playing kept choir resident.

The arena is a list of blocks by address. Each block holds one resident slot: its part, then
its request blocks, the start aligned to the largest alignment asked for. Free space is the
gaps between blocks, so a release merges with its neighbours. A track naming a slot, or a
render of it, counts as a use for LRU.

### Approaches I tried and dropped

- **Loading on the GUI role.** It doesn't reach audio (above).
- **Format 2 with a build-written manifest.** Relocatable bodies with four fix-up kinds,
  placed back to back from `manifest.oxm`. Five synths played. 23 of the 24 synths I
  tried qualified as bodies (macroosc didn't: shared state). But the build had to know every
  machine's placement.
- **The "loadable kit".** Every qualifying synth kept stubs in the base, and its body went in
  a browser kit (`opxy-browser-kit/2`). Bodies could import only three pinned units (divide,
  memory, voice clock), linked first in the module. A key (a CRC of the stock SHA-256 and
  those bytes) bound a body to one build. Things I learned from it: every synth body needed
  only those three SDK routines; a built-in synth costs about 20 KiB on the GUI role (display
  about 7, screen about 13); the 23 bodies together are about 1.98 MB, so they don't all fit
  at once. I dropped it because the base still knew every machine, a manager would have to
  keep a table of what each machine needs, and the key tied every file to one exact base. A
  file has to say what it needs itself, including more memory. That became format 3: the
  self-describing `.xymod`, with an ABI version in place of the key.
- **Loading inside the `0xa0` handler.** I rejected it on paper: it would block A's message
  task for 26 to 68 ms per machine, with several tracks arriving back to back and notes queued
  behind them.
- **Reusing stock's sample-cache worker hook.** Right task, but it runs only when the sample
  manager posts work, so a project load with no sample change would never trigger it. I post
  my own job on the same queue instead.
- **Sending the GUI's per-project "uses" mask to A.** It would cover every pattern, but it
  needs a B-to-A channel (telemetry only goes A to B). I kept it as a possible later prefetch.
- **The GUI reading whole files.** That's slow because files carry their content in `CONT` (my
  test files were 15 to 420 KB each). The packer now writes the GUI's sections first, and `SUMS` gives each section's CRC.
  The audio role still checks the whole file's CRC at every load.
- **`off` lines left out of the slot table.** A project using an `off` machine then opened
  with Prism, and saving lost the machine for good. Now an `off` line takes a slot, is
  registered silent with its numbers, and is never read.

### The safety design

- **Never read files in the render path.** All file work runs in one coalesced `bg_worker`
  job per burst of engine changes.
- **CRC before factory.** A load streams the file once, with every byte going into the CRC:
  the image straight into place, then imports and fix-ups applied as they come. No copy of
  the file takes room. It must be the file registered at boot (size and CRC). The slot gets
  its factory only after the whole CRC matched and the code's caches were synced (`FLUSH`,
  then `IFLUSH`, over 32-byte lines).
- **Per-voice proxies with a generation.** Stock never holds a loaded part's voice object.
  The factory returns the runtime's proxy for that voice index, and the proxy calls the
  object only while the slot's generation is the one it was made in; otherwise it acts as
  silence. A release clears the factory and bumps the generation with interrupts off, then
  frees the block. So a voice stock still holds is never called into freed memory, whether
  or not stock silenced it. A note that starts before its machine is loaded is silent. (This
  safety has a CPU price; see section 4.)
- **Release only what helps.** Victims are slots no track names, least recently used first,
  and only when a trial on a copy shows the load would then fit. Otherwise nothing is
  released.
- **Fail closed, stay registered.** Every check (header, length, CRC, standard version, ABI,
  device, OS, kind, ID, sections, fix-ups in range, calls in reach, imports, room) leaves the
  arena as if the file hadn't been tried. The slot keeps its record and numbers, and the page
  says why. The GUI follows the audio role's word both ways: the failure page while A reports
  a failure, and the part page again once it clears. The GUI never calls a GUI part whose
  audio side isn't loaded.

## 4. Performance

### What profiling showed

Stock's diagnostic runs on the GUI role, so in a profiling build the GUI role also places
every enabled audio part (`--loadable-preload`), in `machines.txt` order, and pins it. The
first device run failed for exactly that reason: the GUI role had never placed an audio part.
Loaded synths get stock's midpoint run only. `profile report` refuses to turn it into a
catalog record. The mixed workload (`opxy-synth-mix-v1`) runs up to five synths, two held
notes each, timed together.

One capture per configuration, sweep off. fm2op loaded and karplus built in, in all three.
Figures are the mean, with the peak in brackets, as % of the 580,352-cycle block:

| | bloom built in | bloom loaded, line 1 | bloom loaded, line 2 |
|---|---:|---:|---:|
| bloom alone | 3.688 (3.949) | 3.850 (4.190) | 3.848 (4.158) |
| fm2op alone (loaded in all) | 3.064 (3.584) | 3.064 (3.600) | 3.053 (3.452) |
| karplus alone (built in) | 1.933 (3.409) | 1.952 (3.453) | 1.959 (3.343) |
| mixed total (3 synths, 2 notes each) | 11.940 (13.504) | 12.232 (14.253) | 11.301 (13.724) |
| bloom's share of the mix | 6.415 (8.125) | 6.833 (8.826) | 6.151 (8.389) |

Stock synths agreed within 0.1% across the builds. Caveat: this is the GUI processor at
GUI-role addresses. The audio role places parts at its own addresses for playback, so this
shows the same kind of effect, not the playback layout itself.

- **Alone, loading cost bloom about 4.4% on the mean and 5 to 6% on the peak.** Both loaded
  positions agreed within 0.05%. The arena is cached exactly like built-in code: stock's CPLB
  tables map all of SDRAM as 64 MiB pages, write-back, L1-cacheable on both sides, and the
  arena sits in the same page as built-in bloom and stock's code. Your heap-voices docs reach
  the same conclusion about heap and module memory. So cacheability isn't the cause.
- **The likely cause is my per-voice proxy.** Every render of a loaded voice went through
  `proxy_render`: index and generation checks, an indirect call, a render count, a clock
  read, a scan of all 64 output words for the peak, and a telemetry offer. From the
  disassembly I estimated 350 to 600 cycles per render with everything in cache. The measured
  gap was 0.162 points: about 940 cycles on the mean, about 1,400 on the peak. Same order.
  The instructions from `bloom_render` through `bloom::render` (2,930 of them) are identical
  in the built-in and loaded copies; only addresses and immediates differ. There are no stubs
  or trampolines: fix-ups patch calls directly.
- **What I changed, unmeasured.** The bookkeeping now runs on a slot's first 8 renders, then
  on one in 64. I estimate that saves 280 to 350 of the ~940 cycles. The rest of the proxy
  (generation check, indirect call) remains. Your `l2_loader` (etcetc000/open-xy#619) avoids
  per-render indirection altogether: it swaps the vtable words and checks liveness in stock's
  voice wrappers before evicting. That's the better trade, and I'd do the same if I redid
  this. A loaded machine should be called the way a built-in one is.
- **In the mix, position matters.** The mixed total differed by 7.6% between the two orders,
  and bloom's share by 10%. The second order even came in under built in. That's the
  cache-placement effect I was looking for, and only the mixed workload shows it. One
  correction to my first reading: the two loaded bloom copies were 12,224 bytes apart, which
  is only 64 bytes apart modulo 4 KiB. So their agreeing when alone doesn't actually rule out
  cache-set effects.

### Cache placement: `--loadable-period`

A development build with `--loadable-period BYTES` (a power of two, 4096 to 65536) starts
each part at a fixed offset modulo BYTES, derived from its ID (FNV-1a, on a cache line and
the part's alignment). So where a part lands in the L1 caches no longer depends on what
`machines.txt` places before it, and different machines usually get different sets. It costs
up to BYTES minus 32 of padding per part. At 16384 that's about 8 KiB on average, about 2 to
3% of the arena for bloom and fm2op, but about 25% of the room those two take; 512 KiB in the
worst case of 32 parts. A single alignment for all parts would make conflicts repeatable
without removing them, which is why the offset comes from the ID. Three configurations are
built with 16384 and haven't been run on the device yet.

On the cache geometry: I first assumed a data cache in each L1 bank. A static read of
stock's startup code (`cplb_ctrl = 0x3b`) says otherwise: the instruction cache is on at
`0x11a0c000..0x11a10000` (16 KiB); the data cache uses bank A only, at
`0x11804000..0x11808000`; bank B is all SRAM. I haven't checked the index period against the
BF70x hardware reference.

### What's unresolved

- **Parity** (https://github.com/trappar/xy-forever/issues/75). Two criteria are still open:
  a loaded machine must cost no more than built in, mean and peak, alone and in the mix; and,
  if position matters, each part's placement must not depend on the machines before it. The
  next device run is planned: built in and both orders with the period, two captures each.
- **Hot code in faster memory** (https://github.com/trappar/xy-forever/issues/76). Nothing is
  built yet. The questions it raises are the ones your `l2_loader` and `hot_code` work
  (etcetc000/open-xy#617) are answering: how the hot set is found and marked, how calls cross
  memory areas (24-bit `CALL` reaches ±16 MiB; my loader refuses an out-of-reach call with
  reason 15; you use veneers), and how code gets into L1 code memory.
- **How a file could mark hot code.** Not decided, and nothing in today's format marks it.
  My proposal: the packer lays out the functions reachable from the audio entries (whole
  input sections) together at the start of the audio part, as your `hot_code` link order
  does. A new non-critical section then states that range, plus the constant tables proven
  to be used only as load bases (as your `l2_escape` proves). A runtime that reads the
  section may copy the range into L2 or L1, repoint the entries, and route calls out of it
  through veneers. A runtime that doesn't read it skips it and runs everything from DDR, so
  files built before or after keep loading. If the loader can derive the hot set from the
  part itself, as `l2_hot` does from a link, the section only saves work.
- **Stock synths' L1** (https://github.com/trappar/xy-forever/issues/166). This is research
  only, a static read of the stock 1.2.1 image:
  - Stock synths hold 19,208 bytes of the 48 KiB of L1 code, in four self-contained groups:
    Drumline 12,640; Drum (sample kit) 2,152; Dissolve, Axis and Organ 960, shared; Sampler
    and Multisampler 3,456. Prism uses none.
  - Each group is entered only through 18 absolute references (14 data words, 4 `CALL.A`),
    and no branch crosses a group boundary. So a group can run from an SDRAM copy once those
    references are repointed. That would make L1 a pool for whatever a project actually
    plays.
  - Free at boot: no L1 code, and 9,816 bytes of L1 data bank B (`0x119059a8..0x11908000`).
    Your `fast_memory` (etcetc000/open-xy#618) found the same 9,816 bytes.
  - I found no stock routine that writes L1 code at run time, so I'd use a small polled MDMA
    copy.
  - In XY Forever's own cold-boot tests, every build that read L1 instruction memory with
    core loads stalled at the logo. My rule since then: DMA only.
  - Your `hot_code` moves 12,288 bytes of Drumline's synthesis. My group boundary gives
    12,640, so it's worth comparing before we both claim bytes.
  - The build steps I planned are
    https://github.com/trappar/xy-forever/issues/168 and
    https://github.com/trappar/xy-forever/issues/169. Your work may make them unnecessary,
    and I'd be glad if it did.
- **What a loaded machine's CPU readout means.** Today the catalog figure is measured built
  in. A loaded synth's figure is midpoint-only and depends on the runtime's call path and on
  placement, so it's a comparison, not a record. For loaded files I'd bind a record to the
  file's SHA-256 and the base it ran on, the way etcetc000/open-xy#347 binds a capture to a
  loaded collection, and require the loaded path to call the machine directly so the two
  figures can converge.

## 5. Comparison with upstream's work

I read etcetc000/open-xy#425 (module files, `.opx`), #394 (file banks and heap voice state),
etcetc000/open-xy#342 (the RAM investigation), #339 and #347 (resident collections and their
profiling), and recent branches: heap voices (merged as #577), `sdk/voice-placement` (#616),
`hot_code` (#617), `fast_memory` (#618) and `l2_loader` (#619).

**What upstream does better, and what I adopted** (as plans, credited to #425; none of it is
built yet):

| From upstream | Why it's better | My issue |
| --- | --- | --- |
| Folder scan of `/open-xy/modules` with stock's directory calls, on both boards | No manager needed; copying a file installs it. I'd keep held numbers in an index the runtime maintains | https://github.com/trappar/xy-forever/issues/172 |
| Imports by name | Survives the export table being reordered or extended. I'd keep names authoritative inside the versioned record | https://github.com/trappar/xy-forever/issues/173 |
| Shift at power-on as safe mode | Recovery from a bad file inside the loader itself, for users without a boot menu above it | https://github.com/trappar/xy-forever/issues/174 |
| The stock heap as memory | About 18.8 MB free on the audio board and 11 to 13 MB on the GUI board (#342), against my 2 to 4 MiB region | https://github.com/trappar/xy-forever/issues/175 |
| Control rows, presets and hidden pages already working | My loader refuses Shift rows and hidden pages | https://github.com/trappar/xy-forever/issues/176 |

Also, `l2_loader` hooks the engine setter itself (`8d50e740`) and adds a tick on the
background service that reconciles each slot with stock's own engine words. That catches
changes a hook missed. I hooked the setter's two call sites instead, and nothing would catch
a third path I didn't find.

On the heap, my one worry is call reach. Your docs give the heap fill as
`0x8c0d0380..0x8d4d0380`, 20 MiB. Code placed low in it is more than 16 MiB from a runtime
near the top, so 24-bit calls into the runtime need veneers or the import table. Run-time
allocation on the audio role from `bg_worker` while stock runs is also unproven. #342 and the
merged heap voices allocate at boot and hold until power-off.

**What I'd keep from `.xymod`:** mostly the things the review of #425 asked for.

- **A fixed identifying header.** Magic, standard version, header size, file size, CRC, ABI
  major.minor, device, stock OS (0 meaning "any OS whose runtime offers this ABI"), kind, ID,
  version. The first 16 bytes keep their meaning in every standard version, so any reader can
  identify, size and check any file.
- **Compatibility rules.** A runtime loads a file when the majors match and the file's minor
  isn't newer. Once it has shipped support for a standard version, it keeps it: a new version
  adds a reader and never replaces one. Data grows through new sections (a critical bit says
  whether an old reader may skip one), appended record fields (every record states its size),
  or capability names in `NEED`. Those rules are what let files on users' devices survive SDK
  changes, which was your main concern on #425.
- **Data, not positional structs.** The descriptor is versioned records the runtime reads, and
  callbacks are entry tables. Machine sources stay 1:1. I think that's the middle answer to
  etcetc000/open-xy#235's question.
- **One part per role.** Audio code only on the audio role; display code and state only on
  the GUI role, the tighter heap.
- **On-demand loading with release,** so the installed library can be bigger than memory.
- **Missing machines as placeholders under held numbers, with a reason.** This covers three
  follow-ups #425 lists: board agreement, a missing module, and safe mode losing engines.

On the direction: #342 proposes a no-go on executable loading, because startup loading of
tables and voice state reaches the 32-engine-slot limit first. For XY Forever the goal isn't
only memory. It's installing and switching mods without writing the OS, across bases, so I'd
still want code loading. I understand if upstream weighs that differently.

## 6. Open problems and what I haven't tried

Beyond the performance items in section 4 and the heap question in section 5:

- **Files without stock addresses:** the generic runtime adapter, so a file is per ABI, not
  per OS version. A table-driven adapter adds a little to `render`, which needs measuring;
  the fallback is a per-machine adapter generated into the part, using exports only.
- **The late failure page** (a GUI-to-A prompt), pattern switches, and the offline-render
  call site.
- **A many-machine test:** all 32 slots, release under heavy voice load, and a load during
  dense playback. No dropout from copies and cache writebacks has shown up so far.
- **GUI parts loaded and released on demand.** They're placed at boot and never freed.
- **Other kinds:** effects (https://github.com/trappar/xy-forever/issues/162); sample engines
  and drum kits (https://github.com/trappar/xy-forever/issues/163), where a base would always
  need the sample and drum services, a memory cost nobody has measured; players
  (https://github.com/trappar/xy-forever/issues/164); and synths with track control
  (https://github.com/trappar/xy-forever/issues/165).
- **Content from `CONT`** written by a manager, and a checker that reports a file's per-role
  sizes against a base.
- **Not tried at all:** signatures on the device (I'd decide trust on the host; the catalog
  can pin SHA-256), the loader with the 4 MiB layout, and a second stock OS version.

## 7. What would help XY Forever

XY Forever (https://github.com/trappar/xy-forever) is a BIOS-style manager: one active base
firmware, with switching between bases and per-base add-on compatibility planned
(https://github.com/trappar/xy-forever/issues/188). I'd like every mod that can load at run
time to do so, with "installed" meaning "available" and enabling or disabling being a
setting (https://github.com/trappar/xy-forever/issues/317). These are the properties that
would let me build on an upstream loader instead of my own. Each is a suggestion with my
reason.

1. **A versioned, self-describing file whose compatibility a host can read without running
   it:** device, stock OS (or "any"), ABI major.minor, needed capabilities, kind. XY Forever
   keeps files for several bases and has to show "runs on 1.2.1 only" and grey out the rest
   before booting. A registry (https://github.com/trappar/xy-forever/issues/70) filters by
   the same fields.
2. **Stated compatibility rules,** and a runtime that keeps loading every shipped format
   version. Then a file installed today keeps working after a base update, or is refused with
   a reason, never misread.
3. **A small base description published with each build:** ABI, standard versions read, each
   role's area size, and numbers held by built-in machines. A manager can then check a
   selection's fit and compatibility on the host.
4. **Per-role sizes in the file** (part sizes and memory requests), so the manager can show
   RAM cost as the user toggles (https://github.com/trappar/xy-forever/issues/292) and refuse
   what can't fit.
5. **Held numbers per machine ID, and placeholders.** Projects should survive adding,
   removing, turning off and switching bases, and the page should say what's missing.
   Whether the index lives in a runtime-maintained ledger or a manager-written file matters
   less to me than that numbers never move.
6. **Agreement between the boards:** a machine either works on both or shows its reason.
7. **On-demand loading with safe release,** so the library isn't capped by memory. Your
   `l2_loader`'s request, reconcile and drain machinery looks like it could manage DDR
   placement of whole parts as well as L2 copies: one residency engine, one memory map.
8. **Loaded at built-in speed or faster:** the machine called as directly as a built-in one,
   hot code identifiable from the file (or derivable by the loader, as your `l2_hot` does
   from a link), and placement a loader controls (cache offset, L2, freed L1). XY Forever's
   bar is that a loaded mod costs no more than built in, mean and peak, alone and mixed.
9. **Every kind that doesn't patch stock:** synths with all their features, effects, sample
   engines, drum kits and players, with the kind in the header from the start. Extensions and
   master processors would stay built in, and XY Forever can keep assembling those.
10. **A manager contract that needs no per-machine knowledge.** The manager places a file,
    flips a line or a setting, and writes the file's content from inside it. It never keeps a
    table of what a machine needs.
11. **Safe mode and a folder scan.** Both are good as #425 has them. XY Forever's boot menu
    sits above them, and it doesn't need anything different.
12. **CPU records bound to the exact file and base,** so a catalog readout for a loaded mod
    means the same thing on every device that loads it.

If any of this is useful, I'm happy to move my work onto your mechanism, split pieces into
small PRs, or run device tests on my OP-XY for your branches. I'd rather there be one loader
for Open-XY than two.
