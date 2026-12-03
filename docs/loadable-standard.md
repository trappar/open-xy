# Machine files (xymod): a standard (draft 1)

A proposal for a file format and firmware contract that lets an OP-XY machine be
installed as one self-describing file, loaded at boot by an Open-XY base firmware that
was built without any knowledge of it. Draft 1 covers synths; section 7 says what the
other classes need. It builds on the working experiment in [loadable.md](loadable.md).

Each statement is marked: **[hw]** proven on an OP-XY (stock OS 1.2.1, 2026-11-16),
**[impl]** implemented in this repository but not run on a device, **[prop]** proposed here.

## Terms

- **Roles.** The OP-XY has two processors that share no memory ([ABI](abi-1.2.1.md#alternate-controls): "GUI and audio share no memory"). The **audio role** (processor A) owns the storage, calls synth factories and renders voices. The **GUI role** (processor B) draws screens, owns menus and reaches files through the link to A. Both run the same OS image and the same Open-XY module. **[hw]**
- **Region.** The memory Open-XY reserves from the stock application heap: 2 MiB (4 MiB experimental), of which the last 16 KiB hold the relocated stock tables ([builder](builder.md#capacity-and-machine-numbers)). Each role has its own copy at the same addresses. The **base module** is linked at its start; the **loadable area** is the rest (`sdk_loadable_area_start` .. `_end`). **[hw]**
- **Base firmware.** Stock `os.ldr` plus the Open-XY module: the runtime, the loader, shared services, extensions and any machines built in.
- **Part.** A relocatable image of one role's code and data for one machine, with its fix-ups and imports. A file has an **audio part** and usually a **GUI part**. (The experiment calls its audio-only file a **body**.)
- **Descriptor.** Everything a role needs to register the machine, as data: the engine record's fields, the parameter names and mappings, pages and the catalog entry.
- **Slot.** A runtime-owned place for one loaded machine on each role.

## 1. Goals and non-goals

Goal: one file per machine, `<id>.xymod`, that any base of the same ABI can load. The firmware manager (XY Forever or any other tool) only chooses which files are present and enabled, and keeps their engine numbers (section 5); it never needs to know what a machine is or needs. A machine that fails to load is absent or silent, never a crash.

**Final form (stated goal).** Every machine on the device is available: its file is installed, and the base loads it when a project (or the menu) needs it and unloads it when nothing uses it; "enabled" then means "installed", and memory limits only how many machines one project uses at once. Draft 1 still loads every `on` line at boot. On-demand loading needs, on the **audio role**: a hook in stock's project load before it calls any factory (load each machine the project names, by its index line), a free-list or per-project reset of the area instead of the bump allocator, and proof that no voice of an unloaded machine is live (stock's voice objects released, the silent proxy covering the gap **[hw]**), with the area's relocated parts never moved while referenced. On the **GUI role**: registration stays at boot (records, pages and rows for every installed machine, about 1 KB each from `DESC`, so the menu lists everything); only a `GUIP` and its display state would load and unload with the page, at page open or project load. Both: the slot keeps its numbers and rows for life; only its parts and request blocks come and go; a load that fails at project load shows the failure message (section 4) on that track.

Stays built into the image, because it patches stock code or is shared by many machines: the runtime and loader; the services (samples, drums, drum sends, drum locks, track control, aux tracks, players, project companions, presets, screen order; [ABI table](abi-1.2.1.md#what-a-build-changes)); extensions; and, for draft 1, every class not listed as loadable in section 7. Non-goals for draft 1: effects, signatures checked on the device, and running parts on a stock OS version other than the one the runtime was built for.

## 2. The file

`<id>.xymod`, where `<id>` is the machine's catalog ID (a lowercase letter, then lowercase letters, digits or `_`, at most 15 characters; [projects](projects.md#open-xymachines)). Little-endian throughout. A 64-byte header, a section table, then sections, each aligned to 4 bytes. **[prop]**

| Offset | Bytes | Field |
| --- | --- | --- |
| 0 | 4 | magic `XYMD`, fixed from now on (a machine file is called an xymod, extension `.xymod`) |
| 4 | 2 | standard version: 3 |
| 6 | 2 | header bytes: 64 (a later version may grow it; readers skip the rest) |
| 8 | 4 | file bytes |
| 12 | 4 | CRC-32 of the whole file, this field read as 0 |
| 16 | 2 + 2 | ABI major, ABI minor: the oldest runtime ABI the file needs (section 3) |
| 20 | 4 | device: `OPXY` |
| 24 | 4 | stock OS: 0 = any OS whose runtime offers this ABI; else one version, `0x00MMmmpp` |
| 28 | 4 | kind: 1 synth; 2 effect, 3 sample, 4 drum kit, 5 player reserved |
| 32 | 16 | machine ID, NUL-padded |
| 48 | 4 | machine version, `0x00MMmmpp` |
| 52 | 4 | flags: bit 0 has a GUI part; others 0 |
| 56 | 4 | section count |
| 60 | 4 | section table offset |

Section table: 16 bytes per section: tag (4 ASCII bytes), offset, bytes, and a word holding the section's version and flags (bits 0-7 minor, 8-15 major, bit 16 **critical**). A reader refuses a critical section it does not read, or reads only at a lower major; it skips any other section it does not know. A required tag missing refuses the file. **[impl]**

| Tag | Read by | Contents |
| --- | --- | --- |
| `IDNT` | both, manager | Display name (the record's native name, 1-15 characters, not a stock name: [registration boundary](api.md#registration-boundary)), author, SPDX licence, home page: length-prefixed UTF-8 |
| `DESC` | both | The descriptor. Implemented (1.1 **[impl]**): record flag, `outputPeakQ31`, flags (stereo, release callback, press, paged), the `hidePages` mask, and per parameter its label, the slot its encoder press moves to, enum steps, LFO strip position, continuous / absent / enum flags and its enum choices in a pool ([layout](loadable.md#the-file)): everything the base generated per machine for the GUI role. DESC 1.2 **[hw]** appends two head words (the display record's offset and bytes, 0 when none; the head is 40 bytes, so a 1.1 reader skips them) and, for a file with a GUI part, the **display record**: its size, the display budget (`paths`, `points`, `nodes`, `texts`, `palette`), flags (1: pad sends as percent, SDK 1.15), the frame's bytes (`draw::Frame` of that budget), the artwork ID stem (IDs `<stem>_node_<i>`, `<stem>_text_<i>`, `<stem>_palette_<i>`) and the artwork file in `content/display/` ([layout](loadable.md#the-file)). To add: for Shift rows, their entries |
| `REQS` | both, manager | Memory requests, below |
| `NEED` | both, manager | Critical. Capabilities the machine needs from the runtime, by name (`memory.voices`, `memory.shared`; later `ui.shift-row`, `ui.hidden-pages`, ...): a count, then 16-bit-length UTF-8 strings. A runtime refuses a file that needs one it does not provide and logs the name |
| `META` | tools only | Free-form key/value pairs (16-bit-length UTF-8 strings): description, tags, home page, licence text, source repository and commit, build info, anything later. Never read by the device |
| `AUDP` | audio role | The audio part |
| `GUIP` | GUI role | Not critical. The GUI part: the machine's display unit **[hw]**. The GUI role draws the machine's own page through it; absent, unreadable (a newer major), or not placeable, the machine shows the runtime's generic page: its name, a status line, and each parameter's label and value under stock's four-control header; no artwork, no animation **[hw]**. A runtime that does not read `GUIP` skips it and shows the generic page |
| `CONT` | manager only | Content files with their paths below `content/`: the composed `display/<name>.svg`, `presets/<name>/*.json`, and the machine's menu entry for `op1_factory.json` |
| `SRCD` | tools only | Optional: `definition.json` and `machine.json` as written |
| `SUMS` | GUI role | Not critical. Each other section's tag and the CRC-32 of its bytes (a count, then 8 bytes per section). The GUI role reads only the header, the table and the sections it uses, which the packer writes first (`SUMS`, `IDNT`, `DESC`, `REQS`, `NEED`, `GUIP`, then `AUDP`, `META`, `CONT`), so it checks each against `SUMS` instead of the whole file's CRC; the audio role checks the whole file **[impl]** |

**Records.** Every binary record states its size, so a later minor appends fields and an older reader skips them: `REQS` holds a count and a record size, then records (role, purpose, 0, bytes, alignment, 0); a part header's entry-table offset is its own size and its last word the fix-up record size; `DESC` states its head and label sizes; strings are length-prefixed. **[impl]**

**The GUI part (step 4, built and run on an OP-XY).** A built-in machine's page is three generated units: `display.cpp` and `display_binding.cpp` (the machine's own `display()` and its binding: plain code over `opxy::draw` types, no stock address), and `screen.cpp` (`OPXY_SCREEN` over `screen_drawing.hpp` and `retained_drawing.hpp`), which calls stock at fixed addresses (screen construct `8d520844`, destroy `8d51fdb8`, control binding `8d521704`, node lookup `8d520308`, draw `8d51fe1c`, text `8d6011f0`, path invalidation `8d5fa9c4`, matrix and palette setters, the note map and amp-envelope getters) and SDK services (`sdk_screen_activation`, `sdk_display_note_activity`, the drum and sample services), and is a template sized at compile time by the display budget (`RetainedDrawing<Frame>`). A part cannot hold `screen.cpp`: it names stock. So, as built: (1) `GUIP` holds only the display unit (`display_binding.cpp` with the machine's `display.cpp`), linked twice and fixed up exactly as `AUDP` by the same code (`link_part`, `place_part`; on the device `place_part` in `loadable.cpp.in`); its entries are 0 `display_reset`, 1 `display_render`, 2 `display_valid`. (2) Its memory: the part's own bss, and a `REQS` GUI block of purpose 3, the `DisplayState` (`display.stateBytes`, `stateAlignment`). The frame is not a request: its size follows from the budget in the display record (`draw::Frame` is ABI), and a fourth purpose would make a runtime of draft 1, which refuses purposes above 3, refuse the whole file instead of ignoring the GUI part. (3) The runtime's part page is a run-time-sized retained renderer: `RetainedDrawing` and `Drawing<Machine>` with the five counts read from the display record (at most the SDK limits), its arrays (`4 nodes + 28 texts + 4 palette + 8 paths` bytes) and the frame placed after the part; it binds the artwork's node, text and palette IDs from the stem, fills `opxy::draw::Input` as `screen_drawing.hpp` does for a synth, calls the part's entries each frame, and applies the validated frame (bounding shades and texts itself). (4) Exports: none beyond ABI 1.0; the six displays built so far import only `___divsi3`, `___modsi3` and `_memset`. A display that needs another SDK routine gets it as an export (minor bump). The artwork is the installed `display/<name>.svg` from `CONT`, named in the display record. Not built: `display_parameter_reset` (no synth calls it; a later entry 3), Shift rows, drum and sample displays.

**Requests** (`REQS`): per role, a list of blocks, each `bytes`, `alignment` (power of two, 4 to 4096), `purpose`. Purposes in draft 1: voice array (`voiceBytes` x `voiceCapacity`, `voiceAlignment`), shared (`sharedBytes`), display state (`display.stateBytes`, GUI role). Every block is zeroed before the machine's first call, as the SDK promises today ([api](api.md): storage starts zeroed, no constructors). A part's own `bss` is also zeroed. The runtime passes block addresses to the callbacks; parts never hard-code them. Today's limits map as follows: `sharedBytes` becomes a shared request (no longer a refusal); `hidePages` and `shift` become descriptor data, served by the `control`, `drums` and `drum_locks` services, which a generic base always links (open question 3); `trackControl` stays a hard limit in draft 1 (section 7).

**Parts** (`AUDP`, `GUIP`): a part header (image bytes, bss bytes, alignment 32-4096, entry table offset = header bytes, at least 32, entry count, import count, fix-up count, fix-up record bytes), the image, the imports (one 4-byte ordinal each, section 3), then the fix-ups, 12 bytes each: offset (4), kind (1: 32-bit word, low half, high half, 24-bit call or jump), base (1: this part, an import, a request block), index (2), addend (4). These are format 2's four kinds **[hw]**, generalised so a fix-up can target an import or a request block. A part's entry table lists its callbacks by role:

| Part | Entries |
| --- | --- |
| audio, synth | `initialize`, `start`, `render`, `destroy`, `release` (0 unless `releaseCallback`). Draft 1 implementation: `factory`, `parameter_name`, since the part still carries the SDK's voice adapter until the generic adapter exists **[impl]** |
| GUI | 0 `display_reset(state, frame)`, 1 `display_render(state, input, frame)`, 2 `display_valid(frame)`: the functions of the generated display unit ([display API](display.md)), nothing else; at least three entries **[hw]**. `display_parameter_reset` would be entry 3 (not built) |

The GUI part is code, not a data-only display description: a machine's `display()` is arbitrary C++ animating its artwork, and a data form would need an interpreter in the runtime and would limit what authors can draw. Cost: about 7 KB of display code per synth on the GUI role. The ~13 KB of per-synth screen adapter code built today ([`screen.hpp`](../sdk/platform/opxy-1.2.1/screen.hpp), [`screen_drawing.hpp`](../sdk/platform/opxy-1.2.1/screen_drawing.hpp)) moves into the runtime once, driven by the descriptor. Likewise the audio adapter ([`voice.cpp.in`](../sdk/platform/opxy-1.2.1/voice.cpp.in)) becomes one generic runtime adapter, so a part holds only the machine's own callbacks; the adapter's per-machine control sweeps become table-driven, a small cost in `render` to measure on hardware (open question 5).

**Integrity.** The header CRC-32 detects corruption on the device. The catalog and the manager pin a release by the SHA-256 of the whole file. Signatures are out of scope: the device has no trust root, every part runs with the OS's full privileges anyway, and trust is decided where the file is chosen (the manager and the catalog), which can verify a signature on the host later without a format change (an unknown section is skipped).

## 3. Imports and the ABI

A part binds to the base only through the runtime's **export table**: a versioned array of addresses indexed by ordinal, at a symbol the loader knows. Ordinals are fixed per ABI major and named in a reference list in `tooling/` (`sdk/abi/exports.json`, to be written); the file stores ordinals, tools show names. Draft 1 exports the SDK routines bodies use today (integer divide, `memset`/`memcpy`, the voice clock: the experiment's pinned units **[hw]**) and every SDK API function that today reaches stock (tempo, pitch increments, note activity, amp envelope, drawing setters). **[prop]**

**Draft 1 implementation choice** (departs from the next paragraph until the generic adapter exists): a part may call stock OS functions at their fixed addresses (as constants inside its SDK adapter), and such a file sets the header's stock-OS field to the one version it was built for (`0x00010201`); a runtime refuses a file for another OS. SDK routines are imports bound through the export table: ABI 1.0 exports `___udivsi3`, `___umodsi3`, `___divsi3`, `___modsi3`, `_memset`, `_memcpy`, `sdk_voice_ticks` ([`sdk/abi/exports.json`](../sdk/abi/exports.json)), and the packer refuses any other reference into the base. Request blocks (voice array, shared state) are fix-up bases, so macroosc's 128 KiB shared state loaded with no change to its source (the revision I tested; today's macroosc imports `___muldi3`, which ABI 1.0 doesn't export). **[impl]**

Rule for stock OS functions: **a part may not reference the stock OS at all.** Today every body reaches stock only through the SDK adapter compiled into it ([`stock.hpp`](../sdk/platform/opxy-1.2.1/stock.hpp) addresses are compile-time constants), and the adapter moves into the runtime (section 2). The runtime is built per OS version, so it carries the addresses; a file is per ABI, not per OS version, and the OS field stays 0. The checker refuses any absolute address in a part outside its own image (today's `check_imports` already refuses undeclared symbols; it must also scan for constant stock addresses). A machine that truly needs a stock function asks for an export (a minor bump) or stays built in.

**ABI version.** Major covers: the export table's ordinals and their signatures; the entry table's order and calling convention; the layouts the runtime passes (`opxy::draw::Input`, `Frame`, the control block, voice and shared pointers); the descriptor and part encodings; and the meaning of request purposes. Adding an export, an entry or a request purpose at the end is a minor bump. A base loads a file when `file.major == base.major` and `file.minor <= base.minor`. The header's standard version covers the container only. The experiment's key (a CRC of the pinned units, binding a file to one build) is replaced by the ABI version. **[prop]**

## Compatibility and evolution

- The header's first 16 bytes (magic, standard version, header bytes, file bytes, CRC) keep their meaning in every standard version, so any reader can identify, size and check any file. Later fields may grow the header; readers skip bytes past those they know.
- A runtime states the range of standard versions it loads (today 3..3) and, once it has shipped support for a version, keeps loading it: a new standard version adds a reader, it never replaces one.
- The file states the oldest runtime ABI it needs (major, minor); a runtime loads it when the majors match and its own minor is not older.
- New data arrives as new sections (non-critical when an old reader may ignore it, critical when it may not), new section minors with appended record fields, or new capability names in `NEED`. A new standard version is needed only when the header's fixed part or the section table changes.
- A registry should record per file: the standard version, the ABI (major.minor), the stock-OS field, the `NEED` capabilities, per-role sizes (from `REQS` and the part headers) and the SHA-256, so a client can filter what a given base can load.

## 4. The base firmware's side

**Slots.** 32 engine slots (the experiment's telemetry word names a loadable machine in five bits **[hw]**). On the audio role a slot holds the 128-byte engine record in the relocated table (factory = the generic slot factory, name, engine and page numbers, flag 0), the placed audio part, its request blocks and its proxies (the silent proxy per voice index **[hw]**). On the GUI role it holds the same record (parameter-name callback = a generic one reading the descriptor), the screen object (76 stock bytes plus generic adapter state, [screens](abi-1.2.1.md#screens)), the placed GUI part, the display state and the descriptor's names and mappings.

**Discovery.** Neither role lists a directory: both read one neutral index, `open-xy/machines/machines.txt`, written only by the manager: one line per machine ever enabled, `<id> <engine> <page> on|off`, in load order. It holds no sizes or needs; it is the device's layout (section 5). The audio role reads it from its storage **[hw]**; the GUI role over the link, at its screen initializer **[hw]**. A folder scan could replace the order and `on|off` later if a stock listing routine is identified on both roles (open question 1).

**Order.** On the audio role, built-in machines register first, then each `on` line in order, at the synth initializer (boot, never the audio path **[hw]**): read the file's prefix (as the GUI role does, plus `AUDP`'s header and entry table), check it, register the record, append the slot's LFO and companion rows; nothing is placed. A machine is placed when a track names it ([xy-forever#69](https://github.com/trappar/xy-forever/issues/69) **[hw]**): at a project load and at a track's engine change, in a job on stock's `bg_worker`, which streams the file (the code read straight into its place, the whole file's CRC checked before the slot gets its factory) and releases unused machines, least recently used first, when the area has no room ([docs/loadable.md](loadable.md#loading-on-demand)). On the GUI role, at the screen initializer (`sdk_startup_screen`, before the built-in pages): read the file, check it the same way, keep `DESC`, register the generic page and then the record (a built-in synth's page also comes first), append the slot's synth control, LFO and companion rows **[hw]**. The catalog adapter and the owned-page check ask the runtime for its registered slots; the preset check answers from the index alone (every `on` line), since stock's preset scan can run before the screen initializer (the GUI log's `preset-check` event shows when it asks). Why there: the synth initializer is the GUI role's earliest hook but the page registrar needs stock's page table, which the screen initializer is the documented point for ([startup](abi-1.2.1.md#startup)); file reads over the link work at that point **[hw]**, as they do at the first frame and at project load **[hw]**. Cost on the GUI role: the reads measured so far take 5-8 ms per small file **[hw]**; the GUI reads each file whole (to check the CRC), so a file costs about that plus its transfer; six files are estimated at 50-100 ms plus transfer, 32 at 0.2-0.3 s plus transfer (the log's `gui used= ms=` gives the real figure). This runs during boot, before the UI is interactive, so it is not split across frames. If transfer dominates (files carry `CONT`: 15-420 KB each in the test), a later minor puts `CONT` last and adds a CRC of the prefix the roles read, so neither role reads content. Loading takes 9-87 ms per synth on the audio role **[hw]**.

**Failures.** Checks, in order: file present; header, length and CRC (the audio role checks the whole file's CRC at each load; the GUI role, and the audio role at boot, check each section they read against `SUMS`); standard version and ABI; device and OS; kind supported; ID matches the line; sections well formed (`DESC` included); every fix-up inside its part and every call in reach **[hw]**; imports within the export table; the part and blocks fit. Any failure leaves the area as if the file had not been tried **[hw]**. A failed `on` line still registers its record (the silent proxy on the audio role) and its page with its held numbers, so a project that uses it opens with that track silent and keeps its engine number, and a later boot with a good file restores it.

**Required behaviour: a machine that did not load says so.** If a project or the menu uses a machine whose file is missing, damaged, needs something the runtime lacks, or did not fit, its track's page shows a plain line naming the machine and the reason, `<id>: <message>`, instead of an empty synth: `not installed`, `damaged file`, `does not fit in memory`, `needs a newer Open-XY`, `for another Open-XY`, `for another OS`, `not for the OP-XY`, `not a synth`, `wrong file name`, `engine number taken`, `too many machines` ([reason table](loadable.md#what-the-base-holds)). A failure on the audio role alone reaches the GUI role through the audio role's status word (telemetry id 25, reason in bits 22-18 **[hw]**). The machine stays in the menu while the menu file names it, so the user can pick it and read why **[hw]**. Both roles write a bounded log beside the index with one line per machine and its reason code **[hw]**; a manager reads it after boot.

## 5. Engine numbers and projects

Projects store engine and page numbers ([identities](abi-1.2.1.md#identities)); presets store the engine name. Open-XY already numbers machines by the firmware's **layout**: a held number per machine ID, a machine new to the layout taking its place from FNV-1a of its ID modulo the pool, or the next free number ([api identity](api.md#identity)). Projects carry a **companion** (`.oxy`) mapping their numbers to machine IDs, so another layout or another user's firmware opens them with the right machines ([projects](projects.md#open-xymachines)).

Recommendation: **the device keeps the layout, in `machines.txt`, and the manager assigns numbers by that same rule** (engine 34-255, page 82-255; numbers already held by the base's built-in machines, listed in the base's `base.json`, are skipped). Numbers are held for good: disabling a machine marks it `off` and keeps its line. The catalog keeps reserving IDs, not numbers, as today ([catalog](catalog.md)). Same device: numbers never change, so projects stay valid. Between devices: the companion maps by ID; without it, the FNV place makes most numbers agree, unless two machines collided on one device and not the other. Failure modes: a project copied without its `.oxy` to a device whose layout differs opens a track with another machine or Prism; a deleted or hand-edited `machines.txt` loses held numbers (the manager should back it up and rebuild it from companions); 222 engine numbers are exhausted only after that many distinct machines on one device. Maintainers decide: whether the rule and `machines.txt` belong to Open-XY's standard (proposed), and whether the four core machines' fixed numbers stay reserved in every layout (proposed: yes).

**What the sources do today [impl]** (how a project survives machines switched off and on, and a move to another device). Numbers: the build gives a machine new to a layout the first free number of the pool (engines 34-255, pages likewise) from its own place, FNV-1a of its ID modulo the pool's size, upward and wrapping, and keeps every number a layout already holds (`tooling/machines.py` `preferred`; [api identity](api.md#identity)); the index records them, and the runtime only reads them. The device keeps a machine's line, numbers held, when it is `off` (`parse_index` skips `off` lines but their IDs stay taken). An `on` machine whose file fails still registers with its numbers, so a project keeps its engine number and the track comes back when the file does. Companions: every save writes `<project>.oxy` listing each machine of the searched companion table by ID with its numbers; with machine files that table is the runtime's, so it lists the built-in machines and every `on` slot, loaded or failed. At project load the reader maps each pattern's number through the companion by ID: a listed machine this firmware has gets this firmware's number; a listed machine it lacks gets stock's fallback, Prism (18) on an instrument track ([companions](abi-1.2.1.md#project-companions)). Consequences: same device, `on` and failed machines: numbers never change, projects stay valid. **An `off` machine is not in the table, so a project that uses it opens that track with Prism, and saving it then loses the machine for good** (the final form removes this: every installed machine registers). Another device: the companion maps by ID, so a machine numbered differently there opens correctly; a machine absent there becomes Prism. Without a companion (a project copied without its `.oxy`), numbers are taken as they are: the FNV place makes most agree, a collision opens another machine or an unregistered number.

## 6. Memory

The loadable area on each role is the region minus the 16 KiB tables minus the base module (2032 KiB minus the module at 2 MiB). The runtime takes the loader, the generic voice and screen adapters, the export table and 32 slots; its size is measured by the first build and published in `base.json` with each role's area size. Placement on the GUI role is the experiment's bump allocator **[hw]**: each part, then its request blocks, at the next address aligned as declared, in `machines.txt` order, nothing freed until restart. On the audio role it is a first-fit arena: a slot's part and blocks in one block, its start aligned to the largest alignment asked for, placed when a track uses it and released when the room is needed and no track uses it **[hw]**. The audio role holds audio parts, voice arrays and shared blocks; the GUI role holds GUI parts and display state. A built-in machine's code sits in the module on both roles; a loaded machine's code only on the role that runs it, so the same area holds more.

The user hits the limit as a machine that does not fit: it is refused at boot (section 4). The manager prevents that: it sums each enabled file's part and request sizes per role (alignment included) from `REQS` and the part headers and refuses to enable one that would not fit, offering the 4 MiB option where the base supports it. The 23 synth bodies total about 1.98 MB, so not every synth fits at once.

Not the OS heap: it is stock's, sized for its interface, projects and samples (the 4 MiB option already takes 2 MiB of it); the parts' 24-bit calls into the runtime reach ±16 MiB, which the region guarantees and a heap block does not; and a heap allocation's behaviour on the audio role at boot is unverified. Loading on demand at project load would need: a hook on the audio role's project load before stock calls factories, a free-list or per-project reset of the area, and a guarantee that no voice of an unloaded machine is live (the silent proxy covers the gap **[hw]**). Not in draft 1.

## 7. Classes of machine

| Class | Draft 1 | Later, with | Stays built in |
| --- | --- | --- | --- |
| Synth (no track control) | Loadable (23 of 24 bodies loaded from the base-built form **[hw]**; self-describing form **[prop]**) | | |
| Synth with shared state, Shift row or hidden pages | Loadable via requests and descriptor data; needs the generic base to link `control`, `drums`, `drum_locks` | | |
| Synth with track control | | GUI-part `control` entries (tick, notes, overlays), a state request, kept bytes through the companion; base links `control` and `aux` | until then |
| Effect | | Effect kind: an audio part and a GUI page, registration on both roles, numbers from the effect pool (63) | until then |
| Sample engine, drum kit | | Kinds 3 and 4 on a base that always links `samples` and `drums` (memory cost on every user); own samples as content | until then |
| Note player | | Kind 5 on a base that links the player hooks | until then |
| Unusual UI (an own page beyond the display API) | Loadable if the display API covers it | New display API features as exports | otherwise |
| Extension, master processor | | | Yes: they patch stock code |

## 8. The firmware manager's contract

Files go in `open-xy/machines/` on the device: `<id>.xymod`, `machines.txt`, `base.json` (from the base), and the logs the base writes. To enable a machine, the manager copies its file, appends or flips its line to `on` (numbers by section 5), checks the memory sums (section 6), then writes content generically from `CONT`: each file below `content/` at its path (only below the machine's own `display/<name>.svg` and `presets/<name>/`, never a stock file), and `content/op1_factory.json` rebuilt from the stock copy plus each enabled machine's menu entry. To disable: flip the line to `off`, remove its content files, rebuild the menu file; the `.xymod` may stay. Writes happen only while the OS is not running. The manager must never need to know a machine's code, callbacks, parameters, services or memory beyond the numbers in `REQS` and the part headers, nor keep any per-machine table of its own.

## 9. Authoring

A machine's repository changes nothing: `definition.json`, `machine.json`, its sources and artwork stay as they are. The build gains a target, `sdk.py pack --machine <folder> --abi <major.minor>`, which compiles the machine against the ABI's headers, links each part twice at two addresses (as the experiment does **[impl]**, [`tooling/loadable.py`](../tooling/loadable.py) `link_relocatable`), derives fix-ups and imports, encodes the descriptor and content, and writes `<id>.xymod`. The rule an author meets: use only the SDK API; any stock address or unexported symbol fails the pack with its name.

Reference tools: the packer (format 2's `pack` exists; format 3 to write); the reference loader (`place` exists, to extend to imports and request blocks; the build already checks that placing a file reproduces the link **[impl]**); a checker, `sdk.py check-xymod <file> [--base base.json]`, that validates a file and reports its per-role sizes (to write); and the device runtime ([`loadable.cpp.in`](../sdk/platform/opxy-1.2.1/loadable.cpp.in), the format 2 loader **[hw]**, to generalise).

## 10. Open questions for the maintainers

Each has the draft's default if nobody objects.

1. Folder scan instead of `machines.txt` order and flags? Default: the index, until a stock directory routine is identified on both roles.
2. Who assigns numbers? Default: the manager, by the existing FNV-1a layout rule; the runtime only reads.
3. Should the generic base always link `control`, `drums` and `drum_locks` so Shift rows and hidden pages load? Default: yes; their stock edits are inert without a client.
4. Forbid stock addresses in parts entirely? Default: yes; SDK functions that reach stock become exports.
5. Is a table-driven audio adapter acceptable in `render`? Default: yes, if hardware profiling shows the cost within noise; otherwise the packer generates a per-machine adapter into the part, using exports only.
6. Signatures on the device? Default: out of scope; the catalog pins SHA-256.
7. Should the catalog list `.xymod` releases (file and hash) for `published` machines? Default: yes.
8. Slot count? Default: 32.
9. Magic and name: keep `XYMD` and `.xymod` with standard version 3? Default: yes.
10. Region per role: one size for both (the same image)? Default: yes; the 4 MiB option stays experimental.

## 11. What exists and the order to build the rest

Steps 1-6 are implemented behind `--loadable` (proven on an OP-XY **[hw]**, the GUI role's registration, the generic page and the failure messages included); the base holds nothing per loadable machine on either role. See [loadable.md](loadable.md) for the device folder, slots, reasons and logs.

Exists: format 2 bodies, the build-written manifest, bump placement and the loader on the audio role, five synths loaded and playing at boot **[hw]**. Each step below ends in a device test.

1. Generic audio adapter: one synth whose audio part has no stock address, in a generic slot, its record still built in on the GUI role. Test: it plays.
2. Format 3 file and `machines.txt`; descriptor-driven registration on the audio role, no per-machine code there. Test: it plays, numbered from the index.
3. The GUI role reads the index and the file, registers from the descriptor with the generic screen (no GUI part yet). Test: it is in the menu, plays, shows its artwork and values.
4. GUI part on the GUI role **[hw]**. Test: the page animates as when built in; a file without `GUIP` shows the generic page.
5. Failure paths: a missing, a corrupt, a wrong-ABI and an oversized file. Test: each is silent or absent with its reason logged; a project using it opens.
6. Requests: shared state. Test: macroosc (128 KiB shared) plays.
7. Content and manager: menu file, artwork and presets written from `CONT`; preset scan follows loaded slots. Test: install and remove a machine with the reference manager.
8. Shift rows and hidden pages with the services linked. Test: a Shift-row synth edits and locks as built in.
9. Packer and checker in `sdk.py`; all 23 synths packed in CI. Test: all load in two boots (they do not fit in one).
10. Later drafts: effects, track control, loading at project load.
