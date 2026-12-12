# Machine files (xymod, experimental)

Steps 1-3 of the [standard](loadable-standard.md). `sdk.py build --loadable <id>`
(repeatable) links a synth's audio side apart from the firmware, as a machine file
(standard version 3) `<id>.xymod`, and writes the index that numbers it. A synth with a
track control, a Shift row, hidden pages, a track stage, its own audio on screen, the device
identity or voices in the stock heap is refused (`tooling/loadable.py` `disqualified`);
shared state is a request block. A loadable machine is not built together with the
`l2_loader` or `hot_code` capability yet: both use the module reservation's free tail,
which is the loadable area.

```sh
python sdk.py build --machine <fm2op> --machine <sift> --machine <karplus> --loadable sift --loadable karplus \
  --loadable-root /yaffs2 --stock-os <stock-1.2.1>/os.ldr --out <builds>/loader
```

The package's `candidate/` holds, below the device root, `<root>/open-xy/machines/`:
each `<id>.xymod` (its display artwork and presets carried in `CONT`) and `machines.txt`,
beside `os.ldr` and `content/` (which also gets the generic page, `display/xymod.svg`).
The default root is `/yaffs2`.

## What the base holds

**Nothing per machine, on either role.** The base links no unit, row, string or symbol
of a machine built with `--loadable`; its numbers come only from the device's index. The
runtime (`loadable.cpp.in`, about 40 KB of code and 63 KB of state: 16 KiB RAM log, 7 KiB
voice proxies, 16.5 KiB generic pages, 4 KiB parameter names, the tables) has 32 generic slots, the loader,
the index parser, the export table, the generic page and the tables the SDK searches per
engine (synth controls, LFO destinations, project companions): startup builds them from
the built-in machines' records (`machine_tables.cpp`), and at each role's first event the
runtime copies their rows into its own tables, with room for a row per slot, points the
SDK's there and appends one row per slot as it registers.

**Audio role**, at its synth initializer, after the built-in engines register: reads
`machines.txt`, then for each `on` line, in order: reads the prefix of `<id>.xymod` (as the
GUI role does below, but `AUDP`'s header and entry table instead of `GUIP`) into the top of
the loadable area, checks it, keeps its plan (the room its part and request blocks take,
their layout, the file's size and CRC), registers the engine with a record built from
`IDNT` (name), `DESC` (record flag, parameter names) and the line (numbers), whose factory
is the slot's, and appends its LFO row (from `DESC`, so a loaded machine with five to eight
parameters routes LFOs on the audio role as when built in) and its companion row. It places
nothing: a machine loads when a track uses it ([loading on demand](#loading-on-demand)). A
refused file registers a silent record with the line's numbers, named by its ID.

**GUI role**, at its screen initializer (`sdk_startup_screen`, before the built-in
screens; the experiment's logs show `synth-init gui`, `screen-init`, then the first
project load): reads the same index and, of each `on` line's file, only the header, the
section table and the sections it uses (`SUMS`, `IDNT`, `DESC`, `REQS`, `NEED`, `GUIP`, which
the packer writes before `AUDP`, `META` and `CONT`; `tooling/loadable.py` `gui_prefix`) into the
top of its own copy of the area over the link, makes the same checks (each section's CRC from
`SUMS` instead of the whole file's), keeps `DESC` (bump-placed in
its area, 0.2-1 KB), places the GUI part when it can draw it (below), and registers, in the
slot: its page (the part page with the machine's own artwork, or the generic page with
asset `xymod.svg`; a stock screen object with the runtime's method table), then the record (name from
`IDNT`, parameter names from `DESC` through the slot's trampoline, numbers from the
line), then its synth control row (encoder cycles, enum steps, continuous and absent
masks, paged flag and a generic value formatter, all from `DESC`), LFO row and companion
row. The catalog adapter and the owned-page check (`startup.cpp.in`) ask the runtime for
its registered slots. The preset check answers from the index alone, for every `on` line,
loaded or not, reading the index first if it has not been read: stock's preset scan can
run at boot before the screen initializer registers anything, so an answer that waited for
registration would hide every loaded machine's factory presets, and with them its folder
in the instrument browser (device test 8). The GUI log records when the scan first asks
(`preset-check slots= registered=`), each slot's catalog decision with its parts
(`catalog ... record= page= svg= admitted|refused`) and, at the first frame, which records
are ours, pages ready and artwork loaded (`first frame record= page= svg=`, bit per slot). A failed file registers the same
way with the ID as name and no parameters. Each `gui slot` line ends with the page the slot
got: `display=part reason=ok at=<part> gui-bytes=<part, state, renderer, frame> part=<image
and bss> imports=<n>`, or `display=generic reason=<why>` (`DISPLAY_REASONS`: `no-part` no
readable `GUIP`, `no-display` no display record, `budget` beyond the SDK's limits,
`no-state` no display-state request, `bad-part`, `bad-fixup`, `reach`, `needs-export` an
export this runtime lacks, `no-room`, `failed` the machine did not load). A later screen initializer re-registers the slots
without reading again.

**The part page** (a file whose `GUIP` the GUI role placed): the machine's own page, as
when built in. After the descriptor, the GUI role places the part (the same `place_part` as
the audio role, its own fix-ups and imports), its display state (`REQS` GUI block, zeroed)
and the run-time renderer: per node its leaf, per text slot its leaf and applied characters,
per palette entry its IDs, per path its geometry and key, then the frame (`draw::Frame` of
the record's budget). The page's asset is the record's artwork (`content/display/<name>.svg`,
installed from `CONT`); each frame it fills `draw::Input` as `screen_drawing.hpp` does for a
synth, calls `display_render`, and when `display_valid` accepts the frame applies it to the
artwork and the header values. When the audio role did not load the machine, the GUI role
never calls the part and the slot shows the failure page (below) instead: at registration
when the audio role's telemetry word is already there, else at the start of the frame that
brings it, by rebuilding the page object in place with the generic artwork; and the part page
again, the same way, when a later word says it loaded (a 17 clears once room is found).
Cost on the GUI role (test 10's six): 4-12 KB per machine, part plus renderer.

**The generic page** (no usable `GUIP`): stock's four-control header
(titles and values, as on every synth page), then the machine's name, a status line, and
one row per parameter, `<label> <value>` (an enum shows its choice, any other control
tenths of a percent), in two columns. The artwork in `CONT` is installed as before but
not drawn.

**A machine that did not load** keeps its numbers, its record (silent on the audio
role) and its page, is admitted to the menu when the menu file names it, and its page's
status line says `<id>: <message>`, from the GUI role's own reason or, when only the
audio role failed (a GUI part it placed is then never drawn), the reason in the audio role's
telemetry word: 1 `not installed`;
2-4 and 12-16 `damaged file`; 5, 6 `for another Open-XY`; 7, 20, 21 `needs a newer
Open-XY`; 8 `not for the OP-XY`; 9 `for another OS`; 10 `not a synth`; 11 `wrong file
name`; 17 `does not fit in memory`; 18 `engine number taken`; 19 `too many machines`;
22 `turned off` (`tooling/loadable.py` `MESSAGES`).

**A machine turned off** (an `off` line) is the same: it takes a slot, is registered silent
with its line's numbers and its companion row, and its file is never read. So a project
using it opens that track with the machine (its page says `<id>: turned off`), not with
Prism, and saving keeps it. Its factory presets stay hidden.

## Loading on demand

The audio role places a machine only when a track uses it ([xy-forever#69](https://github.com/trappar/xy-forever/issues/69)). Both of its calls of stock's
track-engine setter (`8d5b1324` for message `0xa0`, `8d57c87a` before an offline render; profile
service `loadable`) go through `sdk_loader_engine`, which calls stock, records the change and
posts one job per burst to stock's `bg_worker` (`8d4dd728`), below every message task and the
audio thread. A project load sends every track. An engine change reaches the audio role only with the
next note on that track, and only as the net change (changing away and back sends nothing). The job reads A's
engine table (`11b01d48`, tracks 0-7) and, track by track, loads each slot a track names that is
not resident (one that failed, again only for 17):

- **Room.** The arena is the loadable area (`--loadable-area BYTES` caps it in a development
  build, to test the rest): a list of blocks by address, one per resident slot (its part, then
  its request blocks, the start aligned to the largest alignment asked for), first fit, free
  space the gaps between them (`tooling/loadable.py` `Arena`). When no gap fits, the job
  releases resident slots no track names, least recently used first (a track naming it or a
  render of it is a use), but only when a trial on a copy shows that makes room; else the
  load fails with 17 (`does not fit in memory`) and nothing is released (`Residency`).
- **Load.** The file is streamed once, every byte into the CRC: up to the image through the
  placement's own room, the image straight into place, then the imports, the fix-ups
  (applied as they come) and the rest through the room after the image. No copy of the file
  takes room. It must be the file registered at boot (size and CRC, else 4); the slot gets its
  factory only after the whole CRC matched and the code's caches were synced.
- **Release.** Stock never holds a part's own voice object: the factory returns the runtime's
  proxy for the voice index, which calls the object's methods only while its slot's generation
  is the one it was made in, else acts silent. A release clears the factory and bumps the
  generation with interrupts off, then frees the block, so a voice stock still holds is never
  called into freed memory, whether or not stock silenced it at the engine change. A note that
  starts on a machine not loaded yet is silent until the next note after the load.
- **Names.** The audio role's parameter names come from `DESC`, never from a part.
- **Preload.** A development build with `--loadable-preload` (for [profiling](profiling.md#loaded-machines))
  places, at its first job, every enabled slot in the index's order before what the tracks name,
  so the arena's layout follows `machines.txt` (first fit from an empty arena), and pins those
  slots: they are never released. The GUI role then hands the benchmark its slots in the
  index's order (`sdk_benchmark_loaded`: a slot's ID, engine number and factory, only while it is
  placed; it reads no file).
- **Period.** A development build with `--loadable-period BYTES` (a power of two from 4096 to
  65536) starts each part at a fixed address modulo BYTES instead of at its alignment: an
  offset from the machine's ID (FNV-1a, on a cache line and the part's alignment;
  `placement_offset`), so the L1 cache sets its code takes don't depend on which parts were
  placed before it, and different machines' usually differ. 16384 covers the BF707's L1
  caches as stock sets them up: a 16 KiB instruction cache, 4-way, and a 16 KiB data cache in
  data bank A only, bank B being all SRAM ([xy-forever#166](https://github.com/trappar/xy-forever/issues/166)),
  with 32-byte lines. It costs up to BYTES less 32 of padding per part. The arena lines add `period=`.

## The index

`machines.txt`, at most 4096 bytes: one line per machine, `<id> <engine> <page> on|off`,
spaces or tabs between, LF or CRLF, blank lines skipped. An ID is a lowercase letter
then up to 14 lowercase letters, digits or `_`; numbers are 1-255. A malformed line, a
repeated ID or an `on` line beyond the 32nd is logged and skipped. `off` lines keep
their numbers held and take a slot as well. `tooling/loadable.py` `parse_index` is the reference.

## The file

Standard version 3 as [the standard](loadable-standard.md#2-the-file) describes, magic
`XYMD`, ABI 1.0. Written: `IDNT`, `DESC` 1.2 (below), `REQS` (audio: voice array, shared state when present; GUI:
the display state), `NEED` (`memory.voices`, `memory.shared`), `AUDP` (entries `factory`,
`parameter_name`), `GUIP` 1.0, not critical (the display unit `display_binding.cpp`; entries
`display_reset`, `display_render`, `display_validate`; header flag bit 0), `META`, `CONT`.
`loadable.without_gui` writes the same file without `GUIP` (for a test, or what an older
runtime sees). The part is linked twice, 0x12340 apart, keeping relocations (`ld -q`); every
relocation in the image becomes a fix-up by base, and any other changed byte refuses the
build; `place` (the reference loader) must reproduce the link at the area's start. The
voice adapter puts `voices` and `shared` in `.bss.~oxl_voices` and `.bss.~oxl_shared`
for loadable machines only, so default builds are unchanged.

`DESC` 1.1: a head of eight words (record flag, output peak, flags: 1 stereo, 2 release
callback, 4 press, 8 paged; hidden pages; parameter count; head bytes; parameter record
bytes; choice count), one 24-byte record per parameter (label, 16 bytes NUL-terminated;
the slot its encoder press moves to; enum steps; LFO strip position; flags: 1
continuous, 2 absent, 4 enum; first choice and choice count, 16-bit), then the choices,
16 bytes each. Both roles check it (`desc_valid`).

`DESC` 1.2 adds two head words (head bytes 40): the display record's offset in `DESC` and its
bytes (0, 0 without a GUI part). The display record (`DISPLAY`, 96 bytes): its bytes, `paths`,
`points`, `nodes`, `texts`, `palette`, flags (1: pad sends as percent), the frame's bytes, the
artwork ID stem and the artwork file, 32 bytes each, NUL-terminated. Only the GUI role reads
it (`display_of`); a bad record means the generic page, never a refused file.

Loader reasons: 1 no file, 2 bad header, 3 bad length, 4 CRC mismatch, 5 standard
version, 6 ABI major, 7 ABI minor newer, 8 other device, 9 other stock OS, 10 kind,
11 ID mismatch, 12 bad sections, 13 bad part, 14 bad fix-up, 15 call out of range,
16 bad import, 17 no room (even after releasing every machine no track uses), 18 number refused (by the registrar), 19 no free slot,
20 unknown critical section, 21 missing capability, 22 turned off (an `off` line, never read).

## Logs

`<folder>/loader-audio.log` (audio role): at its init, the index (`index slots= area= bytes=`,
or `index missing`), each problem line (`index line <n> malformed | duplicate | no free slot`),
one line per slot (`slot <k> <id> line= engine= page= ready ms= name= need=<room> align=
file=<bytes> fixups= bytes=<prefix read> read-us= check-us= place-us= sync-us= registered=`, or
`... failed reason=<n> [needs=<capability>] registered=`) and `arena at= bytes= [period=] [(limited)]`.
Then per job: `job <n> t= tracks=<changed, bit per track> sp= waited-ms=<since the first
change>`; per change of tracks 0-7 `c t= tr=<track> <before>><after> n=<number> x=<extra>
sp=<stack pointer> at=<1: 0xa0, 2: offline>` (before and after from A's engine table);
`engines <tracks 0-7>`; at the first job of a build with `--loadable-preload`, `preload slots=<n>`, a
`load` line per enabled slot and `pinned=<bit per slot>`; `release <k> <id> t= idle-ms=<since its last use> at= used= free=
largest=` per release; `load <k> <id> t= ms= at= used= bytes= read-us= check-us= place-us=
sync-us= free= largest=` per load (the file's bytes and each stage's time: reading, the CRC,
fix-ups and zeroing, the cache sync of the code; the cycle clock taken as 400 MHz) or `load <k>
<id> t= failed reason=<n> need= free= largest=`; and `resident=<bit per slot> named=<bit per
slot> free= largest=`. The audio role reports each slot in one telemetry word (id 25, tag `0xb`,
slot in bits 27-23, reason 22-18 (0: loaded or not loaded yet), factory calls, renders, starts,
peak bits); a load that changes a slot's reason (a failure, or one cleared) sends its word at
once and holds the word for about 100 ms, other slots' counts waiting, so the GUI catches it
within a few frames. `<folder>/loader.log` (GUI): `index slots= (gui) area=
bytes=`, one line per slot (`gui slot <k> <id> engine= page= ms= name= bytes= read-us= check-us=
place-us= sync-us= parameters=`, `bytes=` what it read, or
`... failed reason=<n> shows=<id>: <message>`, or, when the audio role's word already says it
failed, `... name= audio reason=<n> shows=<id>: <message>`, then `screen= registered=`; a word
that arrives later for a slot with a part page adds `gui slot <k> <id> t= audio reason=<n>
shows=<id>: <message> display=generic reason=failed rebuilt= svg=`, and `... audio reason=0
shows=<id>: its page display=part reason=ok rebuilt= svg=` when a later word clears it), `gui used=
ms=` (the GUI role's total read and check time), in a build with `--loadable-preload` (the
benchmark runs on this role) `arena at= bytes= (gui)`, `preload slots=<n>`, a `load` line per enabled slot
and `pinned=`, as on the audio role, boot and project events (a project load:
`project-load uses=<bit per slot> companion=<none | ignored | stale | other | applied>`, the
slots its patterns name after its companion, and what the companion reader made of it: no
companion, invalid or nothing for this firmware, the project saved since without it (by
stock, which opens every engine above 32 as Prism and keeps that), a machines section for
other firmware, or applied), and every few
seconds a line per slot whose tracks or audio word changed (`s t= slot= <id> tracks= |
audio reason= factory= renders= starts= peak-bits=`; the counts saturate, and the peak is
the output's over a slot's first 8 renders and one in 64 after, which keeps a loaded voice's
render as cheap as a built-in one's). Both logs are kept in RAM (at most
16 KiB, then `full`) and rewritten whole.

## Stock patches from a file (feasibility)

A kind-6 file `<folder>/<id>.xymod` carries a stock patch instead of a machine: `IDNT` and a
critical `PTCH` 1.0 (a count, then per edit its address, length (16-bit), flags (16-bit, 0),
the stock bytes and the new bytes, padded to 4). `<folder>/extensions.txt` lists `<id> on|off`.
`python -m tooling.runtime_patch --service <capability> [--set <value>] --out <dir>` writes the
file and the index from the profile's audited edits of one capability.

Each role applies every `on` file once, the audio role at its synth initializer, the GUI role at
its first file read (stock's preset scan): the header, CRC, stock OS, kind and ID checked; every
site in DDR and outside the module reservation, holding its stock bytes or already the new
ones, or the file changes nothing; then, with interrupts off, the bytes written and each line
written back and invalidated in the instruction cache (`sdk_loader_sync`). Each log gets
`extensions t= event= stock-load= role=`, the bytes each site now holds and `ext <id>
applied= already= us=`, or `refused reason=` (the loader reasons above, and 13 a site outside
DDR or in the reservation, 22 a site holding neither its stock nor its new bytes).

## The core from a file (feasibility)

`python -m tooling.core_file --build <build> --stock-os <os.ldr> --out <dir>` splits a build into an image
that holds only a boot stub and a kind-7 file `<root>/open-xy/core.xymod` that holds the rest
([open-xy#36](https://github.com/trappar/open-xy/issues/36)). The module and every edit are byte for byte the
build's; the loadable area ends 16 KiB below the relocated tables in every build, the room the stub takes.

- **The image** keeps the edits that act before a file can be read, or are data: the heap reservation (2), the
  GUI log sink (1) and the MTP allowlist texts (3). The L1 hook (`11a04260`, LFO engine destinations) stays too,
  since core stores cannot write L1 instruction memory, but enters the stub's trampoline, which goes to the
  core's handler once the core set its slot, else to the stock call it replaced. Two more calls enter the stub
  (`core_stub.cpp`, linked on its own, 2.5 KB): the audio role's at its "init command handler" timing call
  (`8c0b9f10`, right after its file system starts), the GUI role's right after its file system starts
  (`8c0b8480`). A build with `fast_memory` moves, or with an L1 edit that has no trampoline, is refused.
- **The file**: `IDNT`, a critical `CORE` 1.0 (the stub interface, 1; the image's address and bytes; the
  trampolines' slots; the module image) and a critical `PTCH` 1.0 (every other edit, as above).
- **At boot**, each role reads the file into the 1 MiB below the stub, checks it (size, CRC, standard, device,
  stock OS, kind, stub interface, the image inside the reservation below that room, the slots inside the image,
  every edit site in DDR outside the reservation and away from the stub's own sites, holding its stock bytes or
  the new ones), copies the image into place and syncs it, then with interrupts off writes the edits and the
  slots, and zeroes the 1 MiB. A missing or refused file changes nothing, and the OS starts as stock. Each role
  writes one line, `<root>/open-xy/core-audio.log` or `core-gui.log`: `core <role> reason=` (0 loaded, 1 no
  file, then the loader reasons above, 6 another stub interface), the file's and image's bytes, where, the
  edits, and each stage's cycles (`read- check- place- apply-cycles`, hexadecimal, 400 MHz).

## A send effect from a file (feasibility)

A stock-page effect (no Shift row, own audio on screen or bus shift) can be loadable: its file is kind 2,
its audio part's entries `fx_factory` and `fx_parameter_name` (`fx_object.cpp.in`, without benchmark or idle
hooks), and its index line ends in `effect`: `<id> <effect number> <page> on|off effect`
([open-xy#36](https://github.com/trappar/open-xy/issues/36)). Both roles register it with
`sdk_register_effect` under its catalog number, at the same times as a loadable synth, and it shows on
stock's FX page (21) with its catalog entry's default words. There is no GUI part.

- **The object.** Stock builds an effect in place in the mixer's 480-byte slot of its track (sends: 14, 15)
  and calls it through its first word: process (+0x10), init (+0x14, after construction and on an engine
  reset), dry level (+0x1c); no destructor runs. The slot's factory gives the object the runtime's method
  table and keeps its address with the slot and generation (16 entries, one per mixer slot). While the slot
  is not placed it is an absent effect: silent (no output, dry 0). Once placed, its next call builds it again
  in place with the part's factory and gives it its last init, so the block after the load plays it; a
  slot placed again (another generation) builds it again the same way.
- **On demand.** The residency job reads the sends' requested (`84042700 + 4 * track`) and current
  (`8404cb38 + 4 * track`) effects too: a slot either names is in use, so it loads when a send asks for it
  (the GUI's effect setter `8d4e208c` sends message 0xa0 at once) and stays while stock still fades the old
  object. The log's `engines` line ends `| fx <14 requested>/<14 current> <15 requested>/<15 current>`.
- **The list.** Stock reads `fx_types` from `content/op1_factory.json` into its effect list as it is
  (`8d4e08c4`, list `08038028`). A loadable build hooks that insert (`8d4e0a2c`, calling `8d5bd928`):
  an entry whose number is an effect slot's stays only while the slot can play (registered from a file that
  checked, or, read before the GUI role's slots, an enabled line whose file opens), logged
  `fx-list t= slot= effect= gui-loaded= admitted|refused`.

## A sample engine from a file (feasibility)

A sampler-based engine on the stock sampler's page (no pad settings, drum controls, slice timing, sample
analysis or audio telemetry) can be loadable: its file is kind 3, its audio part's entries `factory`
(index, track), `parameter_name` and `sample_engine` (`sample_voice.cpp.in`; the runtime gives the part its
engine number before its factory can run), and its index line ends in `sample`:
`<id> <engine> 2 on|off sample` ([open-xy#36](https://github.com/trappar/open-xy/issues/36)). Both roles
register it as a sampler (record flag 1, stock's sampler page, no page of its own) and add its row to the
sample table, whether or not its file loaded, so a track keeps it as a sampler and plays silence while it
is absent. ABI 1.2 exports what the adapter imports (`sdk_sample_slice_preview`, `stock_audio_tempo`).

- **Its samples.** They go into the file's CONT (`samples/<id>/<name>`), not into `content/`. A loadable build
  hooks the WAV reader's file calls (sample_reader.cpp: fopen `8d4fda5c`, fread `8d4fd7a0`, `8d4fd7e2`,
  `8d4fd80a`, fseek `8d4fd85a`, fclose `8d4fd898`, `8d4fd940`, `8d4fdac4`): a path
  `.../content/samples/<id>/<name>` of a sample slot registered from a checked file opens that file at the
  entry, behind a window (offset, bytes, position per open FILE, 8 at once), so stock's reader, its sample
  cache and projects use the path unchanged; any other path goes to stock. Logged on both roles:
  `sample-open t= path= served slot= <id> offset= bytes=` or `not a sample slot's`, with running totals.
- **Not covered.** Stock's sample browser lists folders on disk, so a served sample is reachable by preset
  or project, not by browsing; AIFF samples are not served.
