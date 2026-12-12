"""Loadable synths, standard version 3 (docs/loadable-standard.md, docs/loadable.md).

A build that names synths with `--loadable <id>` leaves them out of the base: each
machine's voice adapter, sources and native routines are linked apart, against the
finished module's symbols, into the audio part of a self-describing machine file (xymod)
`<id>.xymod`, and its display unit into the file's GUI part. The base has no per-machine
code or data for them on either role: at its synth init the audio role reads the index
`machines.txt`, loads each enabled file into a generic slot and registers the engine with
the numbers the index gives; at its screen init the GUI role registers each from the
file's descriptor and draws its page through the GUI part (loadable.cpp.in).

A part is linked twice, DELTA apart, keeping the link's relocations (`ld -q`). Every
relocation the image holds becomes a fix-up relative to its base: the part itself, a
request block (the voice array and shared state, in sections of their own), or an
import (an SDK routine the runtime's export table binds, sdk/abi/exports.json). Every
byte that differs between the links must be one of them. `place` is the reference
loader; the device's (`load_file` in loadable.cpp.in) follows it check for check.
"""
import json
from pathlib import Path
import re
import struct
import zlib

from . import l2_loader
from .adapters import expand, stock_labels
from .formats import elf32, elf_sections, require

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = 'loadable.cpp.in'
EXPORTS = json.loads((ROOT / 'sdk/abi/exports.json').read_text(encoding='utf-8'))
ABI_MAJOR, ABI_MINOR = EXPORTS['abi']
EXPORT_NAMES = tuple(EXPORTS['exports'])
# The base symbol each export binds: its own name, or the runtime's definition of it.
EXPORT_SYMBOLS = tuple(EXPORTS['defined_by'].get(name, name) for name in EXPORT_NAMES)


def export_symbols(services):
    """The base symbol each export binds in a build linking `services`: kit_absent (answers 0)
    for one whose service the base does not link."""
    return tuple('kit_absent' if EXPORTS['services'].get(name, '') not in ('', *services) else symbol
                 for name, symbol in zip(EXPORT_NAMES, EXPORT_SYMBOLS))
MAGIC, STANDARD, DEVICE = b'XYMD', 3, b'OPXY'
KIND_SYNTH = 1
STOCK_OS = 0x00010201  # the one stock OS a part built here may call (draft 1 implementation choice)
# magic standard header-bytes file-bytes crc abi-major abi-minor device stock-os kind id version flags
# section-count section-table
HEADER = struct.Struct('<4sHHIIHH4sII16sIIII')
SECTION = struct.Struct('<4sIII')  # tag offset bytes version-and-flags
# A section's version and flags word: bits 0-7 minor, 8-15 major, 16 critical. A reader
# refuses a critical section it does not know, or knows only at a lower major; it skips
# a non-critical one.
CRITICAL = 1 << 16
# Each tag this standard version defines: (major, minor, critical).
# GUIP is not critical: a runtime that does not read it shows the generic page instead. Nor
# is L2PL: without it (or without the on-chip loader) the part runs from the heap.
KNOWN = {b'IDNT': (1, 0, True), b'DESC': (1, 4, True), b'REQS': (1, 0, True), b'AUDP': (1, 0, True),
         b'NEED': (1, 0, True), b'GUIP': (1, 0, False), b'CONT': (1, 0, False), b'META': (1, 0, False),
         b'SRCD': (1, 0, False), b'SUMS': (1, 0, False), b'L2PL': (1, 0, False)}
# The runtime's side: the tags it reads and the majors it knows.
READS = {b'IDNT': 1, b'DESC': 1, b'REQS': 1, b'AUDP': 1, b'NEED': 1, b'GUIP': 1, b'SUMS': 1, b'L2PL': 1}
STANDARDS = (3, 3)  # the standard versions this runtime loads, oldest to newest
# Capabilities a file may need (NEED): what every runtime provides, and a base service a
# machine's part needs, which a base offers when it links it (generate's `services`). The
# reference loader (place, checked) stands for a base offering every one.
CAPABILITIES = ('memory.voices', 'memory.shared')
SERVICE = 'service.'  # then a base service's name (native.active_services), such as service.control


def offered(need, services=None):
    """Whether a base linking `services` (None: the reference loader, every one) offers a need."""
    return need in CAPABILITIES or need.startswith(SERVICE) and (services is None or need[len(SERVICE):] in services)
# Records carry their size (in the section or the part header) so later minors can append fields.
PART = struct.Struct('<8I')  # image bss align entry-table(=header bytes) entry-count import-count fixup-count fixup-bytes
FIXUP = struct.Struct('<IBBHI')  # offset kind base index addend
REQUEST = struct.Struct('<BBHIII')  # role purpose 0 bytes alignment 0
DESC_HEAD = struct.Struct('<8I')  # record-flag peak flags hide-pages parameters head-bytes parameter-bytes choices
# DESC 1.2 appends two head words: the display record's offset in DESC and its bytes (0, 0: none).
DESC_TAIL = struct.Struct('<2I')
# DESC 1.3 appends four more: the track control record's offset and bytes, then the Shift
# row record's (0, 0: none); DESC 1.4 two more, the voice record's.
DESC_MORE = struct.Struct('<6I')
# The voice record (DESC 1.4, loaded_voices.hpp Shape): what the base's voice pool holds
# for the synth's engine (interface 0.1): the voice's bytes, alignment and zeroed prefix, the
# voice capacity, the shared state's bytes and alignment.
VOICE = struct.Struct('<6I')
# The base's own bytes per loaded synth (loaded_voices.hpp Machine: its method table and voice
# pool), which the runtime checks (loadable.cpp.in), so the memory figures are exact.
MACHINE_BYTES = 3956


def pool_bytes(voice):
    """The heap block the audio role takes for a synth's pool, voices and shared state, from its
    voice record (loaded_voices.hpp block_bytes)."""
    voice_bytes, voice_align, _zeroed, capacity, shared, shared_align = voice
    up = lambda value, align: -(-value // align) * align
    voices = min(capacity, 27) + 1
    shared_at = up(up(MACHINE_BYTES, voice_align) + voices * up(voice_bytes, voice_align), shared_align)
    return shared_at + (shared or 4) + max(voice_align, shared_align, 4) - 1
# Track control (DESC 1.3): saved bytes, the aux tracks it may take over (a bit per track
# index), flags (CONTROL_FLAGS), the eight controls' defaults on an aux track (Q15 << 16);
# then (DESC 1.4) the control state's bytes and alignment, which the base holds a copy of per
# track (one for a unique machine) in the GUI request CONTROL_STATE.
CONTROL = struct.Struct('<3I8i2I')
CONTROL_UNIQUE, CONTROL_SHARED_LFO, CONTROL_INPUT_NOTES = 1, 2, 4
# A synth's Shift row (DESC 1.3, synth_controls.hpp SynthShift): count, each control's
# choices and default field, then eight 16-byte titles.
SHIFT = struct.Struct('<B8B8B3x128s')
# The display record (DESC 1.2): what the GUI role's run-time renderer needs to draw a GUI
# part's frames on the machine's own artwork: record bytes, the display budget (paths,
# points, nodes, texts, palette), flags, the frame's bytes (draw::Frame, from the budget),
# the artwork ID stem (IDs <stem>_node_<i>, <stem>_text_<i>, <stem>_palette_<i>) and the
# artwork's file name in content/display/, each NUL-terminated.
DISPLAY = struct.Struct('<8I32s32s')
DISPLAY_LIMITS = dict(paths=(0, 4), points=(0, 64), nodes=(1, 512), texts=(0, 32), palette=(1, 16))  # the SDK's
PERCENT_SENDS = 1  # display flag: pad[2..3] as percent + 1 (SDK 1.15)
ARTWORK_ID = re.compile(r'[a-z][a-z0-9_]{0,30}')
LABEL = 16
# DESC 1.1: per parameter its label, then the GUI role's control data (the synth control and
# LFO rows the base generated per machine before): the slot an encoder press moves to, the
# enum's step count, the LFO strip position, flags, and its choices in the pool after the
# records (16-byte labels). Head flags: 1 stereo, 2 release callback, 4 press, 8 paged.
PARAMETER = struct.Struct('<16sBBBBHH')  # label next steps lfo flags first-choice choices
CONTINUOUS, ABSENT, ENUM = 1, 2, 4  # parameter flags
REQUIRED = (b'IDNT', b'DESC', b'REQS', b'AUDP')
MAX_SECTIONS, MAX_REQUESTS, ROLE_REQUESTS = 16, 8, 4  # requests in all, and a role's
WORD, LOW, HIGH, CALL = 1, 2, 3, 4  # fix-up kinds
BASE_PART, BASE_IMPORT, BASE_REQUEST, BASE_ABSOLUTE = 0, 1, 2, 3
ROLE_AUDIO, ROLE_GUI = 1, 2
VOICES, SHARED, DISPLAY_STATE, CONTROL_STATE = 1, 2, 3, 4  # request purposes
HAS_GUI_PART = 1  # header flag
REQUEST_SECTIONS = (('.oxl_voices', VOICES), ('.oxl_shared', SHARED))
# The audio part's entry table (interface 0.1): its callback table (loaded_voices.hpp Audio:
# initialize, start, destroy, render, release); the base holds the voice pool, method table
# and storage.
ENTRIES = ('audio',)
# The GUI part's display callbacks (adapters.generate_loaded_display): reset(state) and
# render(state, input, frame). The base clears the frame's path keys on a reset and checks
# each frame before applying it.
GUI_ENTRIES = ('display_reset', 'display_render')
# Then, for a synth with track control, its callbacks on the state the base passes
# (adapters.generate_loaded_control): reset and control, and save and load when it keeps
# data with projects.
CONTROL_ENTRIES = ('control_reset', 'control', 'control_save', 'control_load')
# Why the GUI role drew a loaded machine's generic page instead of its GUI part (the log's
# `display=generic reason=`); 13-17 are the part's placement refusals (REASONS).
DISPLAY_REASONS = {0: 'ok', 1: 'no-part', 2: 'no-display', 3: 'budget', 4: 'no-state', 13: 'bad-part',
                   14: 'bad-fixup', 15: 'reach', 16: 'needs-export', 17: 'no-room', 18: 'failed'}
EXTENSION = '.xymod'
INDEX = 'machines.txt'
GENERIC_ASSET = 'xymod.svg'  # the generic page's artwork, content/display/ (generic_page)
SLOTS = 32  # the telemetry word names a slot in five bits
INDEX_BYTES = 4096  # the device reads at most this much of the index
ID = re.compile(r'[a-z][a-z0-9_]{0,14}')
LINE = 32  # cache line: every part starts on one
VENEER_BYTES = 10  # P2.H = target; P2.L = target; JUMP (P2): a call out of a part's reach (loadable.cpp.in fix)
SLACK = 64  # per object: section alignment the link may add
MAX_FIXUPS = 16384
MAX_ALIGN = 4096
DELTA = 0x12340  # the second link's distance: changes both halves of every address
DEFAULT_ROOT = '/yaffs2'  # the index and files go in <root>/open-xy/machines
FOLDER = 'open-xy/machines'
R_LOW, R_HIGH, R_CALL, R_JUMP, R_WORD = 6, 7, 10, 13, 18
# Why a file was refused (the device logs the number; docs/loadable.md).
REASONS = {1: 'no file', 2: 'bad header', 3: 'bad length', 4: 'CRC mismatch', 5: 'standard version',
           6: 'interface major differs', 7: 'interface minor differs', 8: 'other device', 9: 'other stock OS', 10: 'kind not supported',
           11: 'ID mismatch', 12: 'bad sections', 13: 'bad part', 14: 'bad fix-up', 15: 'call out of range',
           16: 'bad import', 17: 'no room', 18: 'number refused', 19: 'no free slot', 20: 'unknown critical section',
           21: 'missing capability', 22: 'turned off', 23: 'processors disagree'}


# What a machine's page says when it did not load (the standard's required behaviour):
# "<id>: <message>", from the GUI role's own reason or the audio role's telemetry word.
MESSAGES = {1: 'not installed', 2: 'damaged file', 3: 'damaged file', 4: 'damaged file', 5: 'for another Open-XY',
            6: 'for another Open-XY', 7: 'needs a newer Open-XY', 8: 'not for the OP-XY', 9: 'for another OS',
            10: 'not a synth', 11: 'wrong file name', 12: 'damaged file', 13: 'damaged file', 14: 'damaged file',
            15: 'damaged file', 16: 'damaged file', 17: 'does not fit in memory', 18: 'engine number taken',
            19: 'too many machines', 20: 'needs a newer Open-XY', 21: 'needs a newer Open-XY', 22: 'turned off',
            23: 'processors disagree'}


def failure_message(id, reason):
    return f'{id}: {MESSAGES.get(reason, "did not load")}'


# The generic page (content/display/xymod.svg), shared by every loaded machine without a
# GUI part: the SDK's four-control header, then the machine's name, its status line (a
# failure message, else empty) and one row per parameter, "<label> <value>", in two columns.
PAGE_TEXTS = ('xymod_name', 'xymod_status', *(f'xymod_row_{i}' for i in range(8)))


def page_layout():
    """(id, x, y, size) per text of the generic page."""
    rows = [(f'xymod_row_{i}', 10 + 240 * (i // 4), 120 + 26 * (i % 4), 16) for i in range(8)]
    return [('xymod_name', 10, 58, 30), ('xymod_status', 10, 88, 18), *rows]


def generic_page():
    from .screen import TEMPLATE as HEADER
    body = ''.join(f'  <text id="{id}" transform="matrix(1 0 0 1 {x} {y})" fill="#CBCBCB" '
                   f'font-family="UniversNextPro-Light" font-size="{size}px">-</text>\n' for id, x, y, size in page_layout())
    text = HEADER.read_text(encoding='utf-8')
    require(text.rstrip().endswith('</svg>'), 'Screen template')
    return (text.rstrip()[:-len('</svg>')] + body + '</svg>\n').encode('utf-8')


class Refused(ValueError):
    def __init__(self, reason):
        super().__init__(f'{reason}: {REASONS[reason]}')
        self.reason = reason


def loaded(m):
    """Its place in --loadable (from 1) for a machine linked apart, else False; None, or a
    machine record without the field, is never loadable."""
    return getattr(m, 'loadable', False)


def is_body(m, step):
    """A loadable machine's objects that make its audio part instead of the base."""
    return loaded(m) and (step == 'voice' or step.startswith(('source:', 'native:')))


def is_gui_part(m, step):
    """A loadable machine's object that makes its GUI part: its display unit."""
    return loaded(m) and step in ('display', 'control')


def draws_part(m):
    """Whether a loadable machine's page is its own GUI part: a display the runtime's renderer
    draws. An extended one (definitions.extended_display: affine, quadratic or command paths,
    a full canvas, ...) gets the generic page, with every control, and the build says so."""
    from .definitions import extended_display
    display = m.definition['resources'].get('display')
    return bool(display) and not extended_display(display)


def in_file(m, step):
    """A loadable machine's objects that go into its file, either part, never the base."""
    return is_body(m, step) or is_gui_part(m, step)


def disqualified(m):
    """Why a machine cannot be loadable, or None. Shared state is a request block; a
    service the base calls into per machine (track control, a Shift row, hidden pages, a
    track stage, its own audio on screen, the device identity) is not yet, nor are voices
    in the stock heap (tooling/voice_heap.py), which a load could not give back."""
    from . import audio_telemetry, track_stage, voice_heap
    from .definitions import device_identity
    if m.kind != 'synth':
        return 'not a synth'
    definition = m.definition
    if definition.get('hidePages'):
        return 'hidden pages (a page service)'
    if track_stage.track_stage(m) is not None:
        return 'a track stage (resources.trackStage)'
    if audio_telemetry.users([m]):
        return 'its own audio on screen (the audio transport service)'
    if device_identity(definition):
        return 'the device identity (deviceIdentity)'
    if 'voiceBytes' in definition['resources'] and voice_heap.on_heap(m):
        return 'voices in the stock heap (a pool above the static limit)'
    return None


def check_imports(m, bodies, part='audio'):
    """A part may import only the export table's routines (stock addresses are constants)."""
    from .runtime import symbols
    defined, wanted = set(), set()
    for data in bodies:
        own, imports = symbols(data)
        defined |= own
        wanted |= imports
    outside = sorted(wanted - defined - set(EXPORT_NAMES))
    require(not outside, f'{m.id}: its {part} part imports {", ".join(outside)}, outside the export table')


def check_machines(machines):
    chosen = [m for m in machines if loaded(m)]
    require(len(chosen) <= SLOTS, f'At most {SLOTS} loadable machines')
    for m in chosen:
        reason = disqualified(m)
        require(reason is None, f'{m.id}: cannot be loadable: {reason}')
        if not draws_part(m) and m.definition['resources'].get('display'):
            print(f'{m.id}: its display uses extended drawing, which the loader does not draw yet: '
                  'loaded, it shows the generic page')


def gui_objects(directory, units, m):
    """A loadable machine's GUI part, in link order: its display unit, then each of its own
    source objects that defines something the part imports, until none does. Built in,
    the display shares one image with the engine on each role: weave's display runs the
    engine to draw it, butterfly's reads its tables (in its voice unit, which holds its
    sources). The GUI role gets its own copy, as each role has of a built-in machine."""
    from .runtime import symbols
    mine = [(name, step) for name, owner, step in units if owner is m]
    chosen = [name for name, step in mine if is_gui_part(m, step)]
    pool = [name for name, step in mine if is_body(m, step)]
    if not chosen:
        return []
    table = {name: symbols((Path(directory) / name).read_bytes()) for name in chosen + pool}
    defined = set().union(*(table[name][0] for name in chosen))
    wanted = set().union(*(table[name][1] for name in chosen))
    while True:
        more = [name for name in pool if name not in chosen and table[name][0] & (wanted - defined)]
        if not more:
            return [name for name, _step in mine if name in chosen + more]
        for name in more:
            chosen.append(name)
            defined |= table[name][0]
            wanted |= table[name][1]


def rooms(directory, units, object_memory, which=is_body):
    """Each loadable machine's room (bytes, whole cache lines): what its part's objects
    (`which(m, step, name)`: the audio part's, or its GUI part's) place in memory, request
    blocks included, with slack for section alignment."""
    sizes = {}
    for name, m, step in units:
        if which(m, step, name) if which is not is_body else which(m, step):
            initialized, state = object_memory((Path(directory) / name).read_bytes())
            sizes[m.id] = sizes.get(m.id, 0) + initialized + state + SLACK
    return {id: -(-size // LINE) * LINE for id, size in sizes.items()}


def folder_of(root):
    require(root.startswith(('/yaffs2', '/fat32')) and '"' not in root and '\\' not in root and
            not root.endswith('/') and len(root) <= 80, 'The loadable root must be an absolute /yaffs2 or /fat32 path '
            'of at most 80 characters, without a trailing /')
    return f'{root}/{FOLDER}'


def generate(directory, machines, root, preload=False, disagree=None, l2=False, services=()):
    """loadable.cpp: the runtime (index, slots, loader, export table, the generic page and
    the searched tables). It holds nothing per loadable machine on either role; it is
    sized only by the number of built-in machines, whose table rows it copies
    (machine_tables.cpp builds them from their records). `preload` (--loadable-preload)
    has the GUI role place every enabled machine's audio part as well, for the benchmark,
    which runs there. `disagree` (--loadable-disagree, development) is a machine ID the GUI
    role reports with a wrong CRC, so the processors disagree about it. `l2`: the build links
    the on-chip loader (l2_loader), so the audio role reads each file's L2PL and adds its blob
    when the machine is activated."""
    require(type(preload) is bool and type(l2) is bool, 'Preload and l2 must be booleans')
    require(disagree is None or isinstance(disagree, str) and ID.fullmatch(disagree), 'Invalid machine ID to disagree on')
    folder = folder_of(root)
    declarations = [f'void sdk_export_{k}() __asm__("{name}");' for k, name in enumerate(export_symbols(services))
                    if name != 'kit_absent']
    bound = ', '.join('reinterpret_cast<const void*>(&kit_absent)' if name == 'kit_absent' else
                      f'reinterpret_cast<const void*>(&sdk_export_{k})' for k, name in enumerate(export_symbols(services)))
    offers = [*CAPABILITIES, *(SERVICE + s for s in sorted(services))]
    built = sum(1 for m in machines if not loaded(m))
    values = dict(DECLARATIONS='\n'.join(declarations), FOLDER=folder, ABI_MAJOR=ABI_MAJOR, ABI_MINOR=ABI_MINOR,
                  MACHINE_BYTES=MACHINE_BYTES,
                  STOCK_OS=f'{STOCK_OS:#010x}', SLOTS=SLOTS, INDEX_BYTES=INDEX_BYTES, BUILT_ROWS=built + 1,
                  PRELOAD='true' if preload else 'false', DISAGREE=disagree or '', L2='true' if l2 else 'false',
                  ASSET=GENERIC_ASSET, MESSAGES=', '.join('"' + MESSAGES.get(r, 'did not load') + '"' for r in range(32)),
                  DISPLAY_REASONS=', '.join('"' + DISPLAY_REASONS.get(r, str(r)) + '"' for r in range(32)),
                  EXPORTS=bound, CAPABILITIES=', '.join(f'"{c}"' for c in offers))
    return expand(TEMPLATE, values, Path(directory) / 'loadable.cpp')


SCRIPT = '''/* One loadable part, linked at {address:#x} (tooling/loadable.py). */
OUTPUT_ARCH(bfin)
MEMORY {{ PLACE (rwx) : ORIGIN = {address:#x}, LENGTH = {room:#x} }}
SECTIONS {{
  .text : {{ *(.text .text.*) }} > PLACE
  .rodata : ALIGN(4) {{ *(.rodata .rodata.* .data.rel.ro .data.rel.ro.*) }} > PLACE
  .data : ALIGN(4) {{ *(.data .data.* .sdata .sdata.*) }} > PLACE
  __loadable_image_end = .;
  .bss (NOLOAD) : ALIGN(4) {{ *(.bss .bss.[!~]* .sbss .sbss.* COMMON) }} > PLACE
  __loadable_end = .;
  .oxl_voices (NOLOAD) : ALIGN(4) {{ *(.bss.~oxl_voices) }} > PLACE
  .oxl_shared (NOLOAD) : ALIGN(4) {{ *(.bss.~oxl_shared) }} > PLACE
  .init_array : {{ *(.init_array .init_array.* .ctors .ctors.*) }}
  .fini_array : {{ *(.fini_array .fini_array.* .dtors .dtors.*) }}
  /DISCARD/ : {{ *(.comment .note* .eh_frame .eh_frame_hdr .gcc_except_table) }}
  ASSERT(SIZEOF(.init_array) == 0, "Static constructors are not run by the loader")
  ASSERT(SIZEOF(.fini_array) == 0, "Static destructors are not supported")
}}
'''
IMAGE_SECTIONS = ('.text', '.rodata', '.data')


def link_at(directory, tools, execute, name, objects, symbols_elf, address, room, keep_relocations=False):
    """Link the body objects at `address`; the ELF's path."""
    directory = Path(directory)
    stem = f'{name}.{address:x}'
    script = directory / f'{stem}.ld'
    script.write_text(SCRIPT.format(address=address, room=room), encoding='utf-8')
    elf = directory / f'{stem}{".q" if keep_relocations else ""}.elf'
    execute([tools['ld'], *(['-q'] if keep_relocations else []), '-T', script, f'-Map={elf}.map',
             '--just-symbols', symbols_elf, '-o', elf,
             # An export the runtime defines itself under another name (sdk/abi/exports.json defined_by).
             *(f'--defsym={name}={symbol}' for name, symbol in zip(EXPORT_NAMES, EXPORT_SYMBOLS) if name != symbol),
             *(Path(o) for o in objects)])
    return elf


def image_of(elf, address):
    """(image bytes, bss bytes, alignment, symbols) of a body linked at `address`."""
    data = Path(elf).read_bytes()
    sections, symbols = elf32(data)
    end, stop = symbols['__loadable_image_end']['value'], symbols['__loadable_end']['value']
    require(address <= end <= stop, 'Loadable image bounds out of order')
    image = bytearray(end - address)
    for section in IMAGE_SECTIONS:
        s = sections.get(section)
        if s and s['size']:
            require(address <= s['address'] and s['address'] + s['size'] <= end, 'Loadable section outside its image')
            image[s['address'] - address:s['address'] - address + s['size']] = s['data']
    align = max([h[8] for _at, h in elf_sections(data) if h[2] & 2 and h[5]] + [4])
    return bytes(image), stop - end, align, symbols


def relocations(elf):
    """(address, kind, value) of each relocation `ld -q` kept against the image's sections."""
    data = Path(elf).read_bytes()
    headers = [h for _at, h in elf_sections(data)]
    names = data[headers[struct.unpack_from('<H', data, 50)[0]][4]:]
    result = []
    for h in headers:
        if h[1] != 4 or not h[5]:
            continue
        target = headers[h[7]]
        name = names[target[0]:names.index(b'\0', target[0])].decode('ascii')
        if name not in IMAGE_SECTIONS:
            continue
        symtab = headers[h[6]]
        require(h[9] == 12 and h[5] % 12 == 0 and symtab[1] == 2, 'Invalid loadable relocation table')
        for pos in range(h[4], h[4] + h[5], 12):
            offset, info, addend = struct.unpack_from('<IIi', data, pos)
            value = struct.unpack_from('<I', data, symtab[4] + (info >> 8) * 16 + 4)[0]
            result.append((offset, info & 255, (value + addend) & 0xffffffff))
    return result


def call_target(image, offset, at):
    """Where the 32-bit CALL or JUMP.L at image[offset] (placed at `at`) goes, or None."""
    first, low = struct.unpack_from('<HH', image, offset)
    if first & 0xff00 not in (0xe200, 0xe300):
        return None
    field = (first & 0xff) << 16 | low
    field -= 1 << 24 if field & 1 << 23 else 0
    return (at + offset + 2 * field) & 0xffffffff


def encode_call(image, offset, at, target):
    """Rewrite the CALL/JUMP.L at image[offset] (placed at `at`) for `target`; False when it
    is not one or `target` is beyond its reach (signed 24-bit half-words: -16 MiB to
    +16 MiB - 2)."""
    first = struct.unpack_from('<H', image, offset)[0]
    distance = (target - (at + offset)) & 0xffffffff
    distance -= 1 << 32 if distance & 1 << 31 else 0
    if first & 0xff00 not in (0xe200, 0xe300) or distance & 1 or not -(1 << 24) <= distance < 1 << 24:
        return False
    field = (distance >> 1) & 0xffffff
    struct.pack_into('<HH', image, offset, first & 0xff00 | field >> 16, field & 0xffff)
    return True


def section_headers(elf):
    """{name: section header tuple} of an ELF file."""
    data = Path(elf).read_bytes()
    headers = [h for _at, h in elf_sections(data)]
    names = data[headers[struct.unpack_from('<H', data, 50)[0]][4]:]
    return {names[h[0]:names.index(b'\0', h[0])].decode('ascii'): h for h in headers}


def request_blocks(elf):
    """[(purpose, start, bytes, alignment)] of the request sections a part links, in order."""
    headers = section_headers(elf)
    return [(purpose, headers[name][3], headers[name][5], max(4, headers[name][8]))
            for name, purpose in REQUEST_SECTIONS if name in headers and headers[name][5]]


def link_part(directory, tools, execute, name, objects, symbols_elf, address, room, exports, entries):
    """The audio part: its image with every fix-up site cleared, its fix-ups (offset, kind,
    base, index, addend), imports (ordinals), request blocks (purpose, bytes, alignment) and
    entry offsets; with the image and blocks as linked at `address`. `exports`: the base's
    address of each export, by ordinal."""
    first = link_at(directory, tools, execute, name, objects, symbols_elf, address, room, keep_relocations=True)
    linked_elf = link_at(directory, tools, execute, name, objects, symbols_elf, address, room)
    moved_elf = link_at(directory, tools, execute, name, objects, symbols_elf, address + DELTA, room)
    linked, bss, align, symbols = image_of(linked_elf, address)
    moved, bss2, align2, _ = image_of(moved_elf, address + DELTA)
    blocks, blocks2 = request_blocks(linked_elf), request_blocks(moved_elf)
    require(len(moved) == len(linked) and bss2 == bss and align2 == align and
            [(p, s + DELTA, n, a) for p, s, n, a in blocks] == blocks2, f'{name}: layout depends on the address')
    by_address = {value: ordinal for ordinal, value in enumerate(exports)}
    stop = address + len(linked) + bss
    image, covered, fixups, imports = bytearray(linked), set(), [], []
    for site, kind, value in relocations(first):
        call = kind in (R_CALL, R_JUMP)
        offset = site - address - (2 if call else 0)  # a call's relocation names its second half-word
        width = 2 if kind in (R_LOW, R_HIGH) else 4
        if not 0 <= offset <= len(image) - width:
            continue
        changed = linked[offset:offset + width] != moved[offset:offset + width]
        if kind not in (R_WORD, R_LOW, R_HIGH, R_CALL, R_JUMP):
            require(not changed, f'{name}: relocation kind {kind} at {offset:#x} depends on the address')
            continue
        if call and address <= value < address + len(linked):
            continue  # a branch within the part
        block = next((k for k, (_p, start, size, _a) in enumerate(blocks) if start <= value <= start + size), None)
        if address <= value <= stop:
            base, index, addend = BASE_PART, 0, value - address
        elif block is not None:
            base, index, addend = BASE_REQUEST, block, value - blocks[block][1]
        elif value in by_address:
            if by_address[value] not in imports:
                imports.append(by_address[value])
            base, index, addend = BASE_IMPORT, imports.index(by_address[value]), 0
        else:
            raise ValueError(f'{name}: the address {value:#x} at {offset:#x} is outside the part, its requests '
                             'and the export table')
        require(not covered & set(range(offset, offset + width)), f'{name}: overlapping fix-ups at {offset:#x}')
        covered.update(range(offset, offset + width))
        if kind == R_WORD:
            require(struct.unpack_from('<I', linked, offset)[0] == value, f'{name}: unexpected address word at {offset:#x}')
            struct.pack_into('<I', image, offset, 0)
            fixups.append((offset, WORD, base, index, addend))
        elif kind in (R_LOW, R_HIGH):
            half = struct.unpack_from('<H', linked, offset)[0]
            require(half == (value & 0xffff if kind == R_LOW else value >> 16) and offset % 2 == 0,
                    f'{name}: unexpected address half at {offset:#x}')
            struct.pack_into('<H', image, offset, 0)
            fixups.append((offset, LOW if kind == R_LOW else HIGH, base, index, addend))
        else:
            require(call_target(linked, offset, address) == value and offset % 2 == 0, f'{name}: unexpected call at {offset:#x}')
            struct.pack_into('<HH', image, offset, struct.unpack_from('<H', linked, offset)[0] & 0xff00, 0)
            fixups.append((offset, CALL, base, index, addend))
    stray = [i for i in range(len(image)) if linked[i] != moved[i] and i not in covered]
    require(not stray, f'{name}: {len(stray)} bytes depend on the address without a fix-up (first {stray[:1]})')
    require(len(fixups) <= MAX_FIXUPS, f'{name}: too many fix-ups')
    offsets = [symbols[e]['value'] - address for e in entries]
    require(all(0 <= o < len(linked) and o % 2 == 0 for o in offsets), f'{name}: an entry outside its image')
    return dict(image=bytes(image), linked=linked, address=address, bss=bss, align=max(align, LINE), symbols=symbols,
                fixups=fixups,
                imports=imports, requests=[(p, n, a) for p, _s, n, a in blocks], block_starts=[s for _p, s, _n, _a in blocks],
                entries=offsets)


def pad4(data):
    return data + bytes(-len(data) % 4)


def encode_idnt(name, author='', licence='', home=''):
    """IDNT: display name, author, SPDX licence, home page; each a 16-bit length and UTF-8."""
    out = b''
    for text in (name, author, licence, home):
        raw = text.encode('utf-8')
        out += struct.pack('<H', len(raw)) + raw
    return pad4(out)


def encode_desc(definition, record_flag=0, artwork=None, voice=None):
    """DESC 1.2: the record's flag, the output peak, flags (1 stereo, 2 release callback,
    4 press, 8 paged), the hidden-pages mask, the display record's place, then a PARAMETER
    record per parameter, the pool of enum choices and (with `artwork`, (ID stem, file
    name, flags), and a display in the definition) the display record. The values are
    those a built-in machine's record gives the synth control and LFO tables
    (adapters.synth_control_row and lfo_row)."""
    from .adapters import control_cycles, enum_steps
    from .definitions import control_positions, hidden_pages, paged
    resources, parameters = definition['resources'], definition['parameters']
    flags = (1 if resources.get('stereoOutput') else 0) | (2 if resources.get('releaseCallback') else 0) | \
        (4 if definition.get('press') else 0) | (8 if paged(definition) else 0)
    mask = hidden_pages(definition)
    following = control_cycles(definition) or list(range(8))
    lfo = [(i if position is None else position) % 4 for i, position in enumerate(control_positions(definition))]
    records, pool = b'', []
    for i, p in enumerate(parameters):
        choices = p['mapping'].get('labels', []) if p['mapping']['kind'] == 'enum' else []
        flag = (CONTINUOUS if p['mapping']['kind'] != 'enum' and not p.get('absent') else 0) | \
            (ABSENT if p.get('absent') else 0) | (ENUM if choices and not p.get('absent') else 0)
        first = len(pool)
        if flag & ENUM:
            pool += [c.encode('utf-8')[:LABEL - 1].ljust(LABEL, b'\0') for c in choices]
        records += PARAMETER.pack(p['label'].lower().encode('utf-8')[:LABEL - 1], following[i], enum_steps(p), lfo[i],
                                  flag, first, len(choices) if flag & ENUM else 0)
    require(len(pool) < 0x10000, 'Too many enum choices for DESC')
    head = DESC_HEAD.size + DESC_TAIL.size + DESC_MORE.size
    body = records + b''.join(pool)
    display = encode_display(resources['display'], *artwork) if artwork and resources.get('display') else b''
    control, shift = encode_control(definition), encode_shift(definition)
    voice = VOICE.pack(*voice) if voice else b''
    at = head + len(body) + len(display)
    return DESC_HEAD.pack(record_flag, resources.get('outputPeakQ31', 0) & 0xffffffff, flags, mask, len(parameters),
                          head, PARAMETER.size, len(pool)) + \
        DESC_TAIL.pack(head + len(body) if display else 0, len(display)) + \
        DESC_MORE.pack(at if control else 0, len(control), at + len(control) if shift else 0, len(shift),
                       at + len(control) + len(shift) if voice else 0, len(voice)) + \
        body + display + control + shift + voice


def encode_control(definition):
    """The track control record (CONTROL), or nothing (adapters.track_control_row's fields)."""
    from .adapters import catalog_defaults
    control = definition['resources'].get('trackControl')
    if not control:
        return b''
    flags = (CONTROL_UNIQUE if control.get('unique') else 0) | (CONTROL_SHARED_LFO if control.get('sharedLfo') else 0) | \
        (CONTROL_INPUT_NOTES if control.get('inputNotes') else 0)
    aux = sum(1 << (t - 1) for t in control.get('aux', ()))
    return CONTROL.pack(control.get('savedBytes', 0), aux, flags, *(d << 16 for d in catalog_defaults(definition)),
                        control['stateBytes'], control['stateAlignment'])


def encode_shift(definition):
    """The Shift row record (SHIFT), or nothing (adapters.synth_control_row's SynthShift)."""
    from .adapters import shift_row_tables
    from .definitions import synth_shift
    shift = synth_shift(definition)
    if not shift:
        return b''
    tables = shift_row_tables(definition)
    titles = b''.join(('' if p.get('absent') else p['label'].lower()).encode('utf-8')[:LABEL - 1].ljust(LABEL, b'\0')
                      for p in shift).ljust(8 * LABEL, b'\0')
    return SHIFT.pack(tables['count'], *map(int, tables['choices'].split(', ')),
                      *map(int, tables['defaults'].split(', ')), titles)


def frame_bytes(budget):
    """The bytes of draw::Frame for a display budget (adapters.drawing_layout)."""
    from .adapters import drawing_layout
    return drawing_layout(budget)['FRAME_BYTES']


def renderer_bytes(budget):
    """The GUI role's run-time renderer for one part page, beside the frame: per node its
    leaf, per text slot its leaf and applied characters, per palette entry its IDs, per
    path its validated geometry and applied key (loadable.cpp.in PartPage)."""
    return 4 * budget['nodes'] + 28 * budget['texts'] + 4 * budget['palette'] + 8 * budget['paths']


def encode_display(budget, stem, asset, flags=0):
    require(ARTWORK_ID.fullmatch(stem) and re.fullmatch(r'[A-Za-z0-9_.-]{1,27}\.svg', asset), 'Bad display artwork names')
    return DISPLAY.pack(DISPLAY.size, *(budget[k] for k in DISPLAY_LIMITS), flags, frame_bytes(budget),
                        stem.encode('ascii'), asset.encode('ascii'))


def display_of(desc):
    """(display record as a dict, 0), or (None, the DISPLAY_REASONS code): the checks the GUI
    role makes before it places a GUI part (loadable.cpp.in display_record)."""
    head = DESC_HEAD.unpack_from(desc)[5]
    at, size = DESC_TAIL.unpack_from(desc, DESC_HEAD.size) if head >= DESC_HEAD.size + DESC_TAIL.size else (0, 0)
    if not size:
        return None, 2
    if at % 4 or at < head or size < DISPLAY.size or at > len(desc) or size > len(desc) - at:
        return None, 2
    record, *counts, flags, frame, stem, asset = DISPLAY.unpack_from(desc, at)
    stem, asset = stem.split(b'\0', 1)[0], asset.split(b'\0', 1)[0]
    if record < DISPLAY.size or record % 4 or not stem or not asset or not ARTWORK_ID.fullmatch(stem.decode('latin-1')) or \
            len(asset) > 31:
        return None, 2
    budget = dict(zip(DISPLAY_LIMITS, counts))
    if any(not low <= budget[k] <= high for k, (low, high) in DISPLAY_LIMITS.items()) or \
            (budget['points'] >= 2) != (budget['paths'] > 0) or budget['paths'] > budget['nodes'] or \
            frame != frame_bytes(budget):
        return None, 3
    return dict(budget, flags=flags, frame_bytes=frame, stem=stem.decode('ascii'), asset=asset.decode('latin-1')), 0


def decode_desc(data):
    """DESC as the GUI role reads it: a dict of the head and each parameter's record."""
    flag, peak, flags, mask, count, head, stride, choices = DESC_HEAD.unpack_from(data)
    require(head >= DESC_HEAD.size and stride >= PARAMETER.size and count <= 8 and
            head + stride * count + LABEL * choices <= len(data), 'Bad DESC')
    pool = [data[head + stride * count + LABEL * k:][:LABEL].rstrip(b'\0').decode('utf-8') for k in range(choices)]
    parameters = []
    for i in range(count):
        label, following, steps, lfo, pflags, first, n = PARAMETER.unpack_from(data, head + stride * i)
        require(following < 8 and lfo < 4 and first + n <= choices, 'Bad DESC parameter')
        parameters.append(dict(label=label.rstrip(b'\0').decode('utf-8'), next=following, steps=steps, lfo=lfo,
                               flags=pflags, choices=pool[first:first + n]))
    return dict(record_flag=flag, peak=peak, flags=flags, hide_pages=mask, parameters=parameters,
                display=display_of(data)[0], control=desc_record(data, 0, CONTROL), shift=desc_record(data, 1, SHIFT),
                voice=desc_record(data, 2, VOICE))


def desc_record(data, which, record):
    """DESC's track control (0) or Shift row (1) record (1.3), or voice record (2, 1.4),
    unpacked, or None, with the checks the runtime makes (loadable.cpp.in desc_record)."""
    head = DESC_HEAD.unpack_from(data)[5]
    if head < DESC_HEAD.size + DESC_TAIL.size + 8 * (which + 1):
        return None
    at, size = struct.unpack_from('<2I', data, DESC_HEAD.size + DESC_TAIL.size + 8 * which)
    if not at or size < record.size or at % 4 or at < head or at > len(data) or size > len(data) - at:
        return None
    return record.unpack_from(data, at)


def encode_reqs(requests, role=ROLE_AUDIO, gui=()):
    """REQS: `requests` for `role`, then `gui`'s for the GUI role, each (purpose, bytes, alignment)."""
    rows = [(role, *r) for r in requests] + [(ROLE_GUI, *r) for r in gui]
    return struct.pack('<2I', len(rows), REQUEST.size) + b''.join(REQUEST.pack(r, p, 0, n, a, 0) for r, p, n, a in rows)


def encode_strings(strings):
    """A count, then each string as a 16-bit length and UTF-8 (NEED; META as key, value pairs)."""
    out = struct.pack('<I', len(strings))
    for text in strings:
        raw = text.encode('utf-8')
        out += struct.pack('<H', len(raw)) + raw
    return pad4(out)


def decode_strings(data):
    strings, at = [], 4
    for _ in range(struct.unpack_from('<I', data)[0]):
        length = struct.unpack_from('<H', data, at)[0]
        strings.append(data[at + 2:at + 2 + length].decode('utf-8'))
        at += 2 + length
    return strings


def encode_meta(pairs):
    """META: free-form key/value pairs for tools and registries; the device never reads it."""
    return encode_strings([x for key, value in sorted(pairs.items()) for x in (key, str(value))])


def needs(m, part):
    """The capabilities a machine's file needs (NEED): request memory, and the base services
    it uses (native.service_users: track control, aux tracks, the Shift row's drums and locks)."""
    from .native import active_services, config, service_users
    purposes = {p for p, _n, _a in part['requests']}
    memory = [name for name, purpose in (('memory.voices', VOICES), ('memory.shared', SHARED)) if purpose in purposes]
    services = active_services(config(), service_users([m]))
    return memory + [SERVICE + s for s in sorted(services)]


def gui_entries(m):
    """The GUI part's entry symbols, in table order."""
    control = track_control_of(m)
    return [f'_{m.prefix}_{e}' for e in GUI_ENTRIES] + \
        [f'{m.prefix}_{e}' for e in CONTROL_ENTRIES[:(4 if control.get('savedBytes') else 2) if control else 0]]


def track_control_of(m):
    return m.definition['resources'].get('trackControl') or {}


def encode_part(part):
    image = part['image']
    return PART.pack(len(image), part['bss'], part['align'], PART.size, len(part['entries']), len(part['imports']),
                     len(part['fixups']), FIXUP.size) + struct.pack(f'<{len(part["entries"])}I', *part['entries']) + pad4(image) + \
        struct.pack(f'<{len(part["imports"])}I', *part['imports']) + b''.join(FIXUP.pack(*f) for f in part['fixups'])


def encode_cont(files):
    """CONT: {path below content/: bytes}, carried for the manager, never read by the runtime."""
    out = struct.pack('<I', len(files))
    for path, data in sorted(files.items()):
        raw = path.encode('utf-8')
        out += pad4(struct.pack('<H', len(raw)) + raw) + struct.pack('<I', len(data)) + pad4(data)
    return out


def decode_cont(data):
    files, at = {}, 4
    for _ in range(struct.unpack_from('<I', data)[0]):
        length = struct.unpack_from('<H', data, at)[0]
        path = data[at + 2:at + 2 + length].decode('utf-8')
        at += 2 + length + (-(2 + length) % 4)
        size = struct.unpack_from('<I', data, at)[0]
        files[path], at = data[at + 4:at + 4 + size], at + 4 + size + (-size % 4)
    return files


def pack(id, sections, version=0, flags=0, abi=(ABI_MAJOR, ABI_MINOR), stock_os=STOCK_OS, kind=KIND_SYNTH,
         device=DEVICE, standard=STANDARD):
    """A standard-version-3 file: header, section table, SUMS (each other section's CRC-32, for
    the GUI role, which reads only gui_prefix), the sections (each 4-aligned), CRC-32 last."""
    sections = [s for s in sections if s[0] != b'SUMS']
    sections = [(b'SUMS', encode_sums(sections)), *sections]
    table = HEADER.size
    at = table + SECTION.size * len(sections)
    rows, body = b'', b''
    for tag, data, *word in sections:
        major, minor, critical = KNOWN.get(tag, (1, 0, False))
        rows += SECTION.pack(tag, at + len(body), len(data), word[0] if word else major << 8 | minor | critical << 16)
        body += pad4(data)
    size = at + len(body)
    header = HEADER.pack(MAGIC, standard, HEADER.size, size, 0, abi[0], abi[1], device, stock_os, kind,
                         id.encode('ascii'), version, flags, len(sections), table)
    data = bytearray(header + rows + body)
    struct.pack_into('<I', data, 12, zlib.crc32(data))
    return bytes(data)


def encode_sums(sections):
    """SUMS 1.0: a count, then per section its tag and the CRC-32 of its bytes."""
    return struct.pack('<I', len(sections)) + b''.join(struct.pack('<4sI', t, zlib.crc32(d)) for t, d, *_ in sections)


def unpack(data):
    """The header's fields and the sections, [(tag, bytes, word)], of a well-formed file
    (SUMS, which pack derives, left out)."""
    (magic, standard, header_bytes, size, crc, major, minor, device, stock_os, kind, id, version, flags, count,
     table) = HEADER.unpack_from(data)
    sections = []
    for k in range(count):
        tag, offset, length, word = SECTION.unpack_from(data, table + k * SECTION.size)
        if tag != b'SUMS':
            sections.append((tag, data[offset:offset + length], word))
    return dict(id=id.rstrip(b'\0').decode('ascii'), version=version, flags=flags, abi=(major, minor),
                stock_os=stock_os, kind=kind, device=device, standard=standard, sections=sections)


def with_content(data, files):
    """The file with its CONT section replaced by `files`."""
    fields = unpack(data)
    sections = [s for s in fields.pop('sections') if s[0] != b'CONT'] + ([(b'CONT', encode_cont(files))] if files else [])
    return pack(sections=sections, **fields)


def power_of_two(value, low, high):
    return low <= value <= high and not value & (value - 1)


def desc_valid(desc):
    """DESC 1.1's checks, as the device makes them (loadable.cpp.in place)."""
    _flag, _peak, _flags, _mask, count, head, stride, choices = DESC_HEAD.unpack_from(desc)
    if count > 8 or head < 32 or head % 4 or head > 256 or stride < PARAMETER.size or stride % 4 or stride > 256 or \
            choices > 4096 or head + stride * count + LABEL * choices > len(desc):
        return False
    for i in range(count):
        r = desc[head + stride * i:]
        first, n = struct.unpack_from('<HH', r, 20)
        if r[15] or r[16] > 7 or r[18] > 3 or first + n > choices or (r[19] & ENUM and not n):
            return False
    return all(desc[head + stride * count + LABEL * c + 15] == 0 for c in range(choices)) and voice_valid(desc)


def voice_valid(desc):
    """DESC 1.4's voice record, as the device checks it (loaded_voices.hpp valid): present,
    alignments powers of two up to 4 KiB, a voice of whole words with its zeroed prefix
    inside it, a capacity of 1-256."""
    record = desc_record(desc, 2, VOICE)
    if record is None:
        return False
    voice, voice_align, zeroed, capacity, shared, shared_align = record
    return power_of_two(voice_align, 1, MAX_ALIGN) and power_of_two(shared_align, 1, MAX_ALIGN) and \
        0 < voice < 1 << 20 and voice % 4 == 0 and zeroed <= voice and 1 <= capacity <= 256 and shared < 1 << 24


GUI_READS = (b'SUMS', b'IDNT', b'DESC', b'REQS', b'NEED', b'GUIP')  # what the GUI role reads of a file


def gui_prefix(data):
    """The bytes of a file the GUI role reads (loadable.cpp.in place): the header, the
    section table and everything up to the end of the last GUI_READS section."""
    count, table = struct.unpack_from('<II', data, 56)
    end = table + SECTION.size * count
    for k in range(count):
        tag, offset, length, _word = SECTION.unpack_from(data, table + k * SECTION.size)
        if tag in GUI_READS:
            end = max(end, offset + length)
    return data[:end]


def checked(data, at, end, line_id, crc_checked=True, copy_room=True):
    """The checks both roles make on a file before placing anything (loadable.cpp.in
    place): the sections this runtime reads, by tag, the top of the room below the file's
    scratch copy at the area's top (`end`; with copy_room=False, as the audio role streams
    the file, `end` itself), the stock-OS field, the name and the requests
    [(role, purpose, bytes, alignment)]. The GUI role reads only gui_prefix, so it checks
    each section it reads against SUMS (when present) instead of the whole file's CRC
    (crc_checked=False). Raises Refused."""
    if len(data) < HEADER.size:
        raise Refused(2)
    (magic, standard, header_bytes, size, crc, major, minor, device, stock_os, kind, raw_id, _version, _flags, count,
     table) = HEADER.unpack_from(data)
    if magic != MAGIC or header_bytes < HEADER.size or header_bytes % 4:
        raise Refused(2)
    if size != len(data) or size % 4:
        raise Refused(3)
    if copy_room and (size > end or (end - size) & ~31 < at):
        raise Refused(17)
    limit = (end - size) & ~31 if copy_room else end
    if crc_checked and zlib.crc32(data[:12] + bytes(4) + data[16:]) != crc:
        raise Refused(4)
    if not STANDARDS[0] <= standard <= STANDARDS[1]:
        raise Refused(5)
    if major != ABI_MAJOR:
        raise Refused(6)
    if minor != ABI_MINOR:
        raise Refused(7)
    if device != DEVICE:
        raise Refused(8)
    if stock_os not in (0, STOCK_OS):
        raise Refused(9)
    if kind != KIND_SYNTH:
        raise Refused(10)
    id = raw_id.split(b'\0', 1)[0]
    if id.decode('latin-1') != line_id or raw_id[len(id):].strip(b'\0'):
        raise Refused(11)
    if count > MAX_SECTIONS or table % 4 or table < header_bytes or table + SECTION.size * count > size:
        raise Refused(12)
    found = {}
    for k in range(count):
        tag, offset, length, word = SECTION.unpack_from(data, table + k * SECTION.size)
        if offset % 4 or offset < header_bytes or offset > size or length > size - offset or tag in found:
            raise Refused(12)
        found[tag] = None
        if tag not in READS or (word >> 8 & 255) > READS[tag]:
            if word & CRITICAL:
                raise Refused(20)
            continue  # skipped: not this runtime's, or a newer major it may ignore
        found[tag] = data[offset:offset + length]
    if any(found.get(tag) is None for tag in REQUIRED):
        raise Refused(12)
    if not crc_checked and found.get(b'SUMS') is not None:  # the GUI role: each section it reads
        sums = found[b'SUMS']
        n = struct.unpack_from('<I', sums)[0] if len(sums) >= 4 else 17
        if n > MAX_SECTIONS or 4 + 8 * n > len(sums):
            raise Refused(12)
        listed = dict(struct.unpack_from('<4sI', sums, 4 + 8 * k) for k in range(n))
        for tag in GUI_READS[1:]:
            if found.get(tag) is not None and listed.get(tag) != zlib.crc32(found[tag]):
                raise Refused(4)
    if found.get(b'NEED') is not None:
        need = found[b'NEED']
        count, at_ = (struct.unpack_from('<I', need)[0], 4) if len(need) >= 4 else (17, 0)
        if count > 16:
            raise Refused(12)
        for _ in range(count):
            length = struct.unpack_from('<H', need, at_)[0] if at_ + 2 <= len(need) else 1 << 16
            if at_ + 2 + length > len(need):
                raise Refused(12)
            if not offered(need[at_ + 2:at_ + 2 + length].decode('latin-1')):
                raise Refused(21)
            at_ += 2 + length
    idnt, desc, reqs, _audp = (found[tag] for tag in REQUIRED)
    name_bytes = struct.unpack_from('<H', idnt)[0] if len(idnt) >= 2 else 0
    name = idnt[2:2 + name_bytes]
    if not 1 <= name_bytes <= 15 or len(name) != name_bytes or not all(32 <= c < 127 for c in name):
        raise Refused(12)
    if len(desc) < DESC_HEAD.size or DESC_HEAD.unpack_from(desc)[0] > 1 or not desc_valid(desc):
        raise Refused(12)
    requests, stride = struct.unpack_from('<2I', reqs) if len(reqs) >= 8 else (MAX_REQUESTS + 1, 0)
    if requests > MAX_REQUESTS or stride < REQUEST.size or stride % 4 or stride > 256 or len(reqs) < 8 + stride * requests:
        raise Refused(12)
    blocks = []
    for k in range(requests):
        role, purpose, _zero, bytes_, alignment, _zero2 = REQUEST.unpack_from(reqs, 8 + k * stride)
        if role not in (ROLE_AUDIO, ROLE_GUI) or not 1 <= purpose <= 4 or not power_of_two(alignment, 4, MAX_ALIGN) or \
                bytes_ >= 1 << 28:
            raise Refused(12)
        blocks.append((role, purpose, bytes_, alignment))
        if sum(1 for b in blocks if b[0] == role) > ROLE_REQUESTS:
            raise Refused(12)
    return dict(sections=found, limit=limit, stock_os=stock_os, name=name.decode('ascii'), desc=desc, requests=blocks)


def place(data, at, end, exports, line_id):
    """The reference loader, audio role: the file's audio part placed at the first address
    from `at` aligned as it and its blocks ask, its request blocks after it, then its veneers,
    all below `end`. Returns at, image, bss, blocks [(address, bytes, purpose)], entries
    (addresses), end (of the blocks), veneers, name, record_flag. Raises Refused."""
    f = checked(data, at, end, line_id, copy_room=False)
    blocks = [(p, n, a) for role, p, n, a in f['requests'] if role == ROLE_AUDIO]
    placed = place_part(f['sections'][b'AUDP'], at, end, exports, blocks, f['stock_os'], len(ENTRIES))
    return dict(placed, name=f['name'], record_flag=DESC_HEAD.unpack_from(f['desc'])[0])


def place_gui(data, at, end, exports, line_id):
    """The reference loader, GUI role: the descriptor copied at `at` (4-aligned); then, when
    the file has a GUI part the runtime can draw (display record, budget, display state),
    the part at the next address aligned as it asks, its GUI request blocks, and the run-time
    renderer (renderer_bytes, then the frame). Returns desc_at, display ('part' or
    'generic'), why (DISPLAY_REASONS), part (place_part's result, or None), state (its
    address), renderer (address, bytes), gui_bytes (part to renderer end) and end. Raises
    Refused when the file itself is refused (the machine's failure page). It reads only
    gui_prefix: SUMS stands in for the whole file's CRC."""
    f = checked(data, at, end, line_id, crc_checked=False)
    desc_at = -(-at // 4) * 4
    desc_end = desc_at + len(f['desc'])
    if desc_end > f['limit']:
        raise Refused(17)
    result = dict(desc_at=desc_at, display='generic', why=0, part=None, state=None, renderer=None, gui_bytes=0,
                  end=desc_end)
    display, why = display_of(f['desc'])
    if f['sections'].get(b'GUIP') is None:
        why = 1
    blocks = [(p, n, a) for role, p, n, a in f['requests'] if role == ROLE_GUI]
    if not why and DISPLAY_STATE not in [p for p, _n, _a in blocks]:
        why = 4
    if not why:
        try:
            part = place_part(f['sections'][b'GUIP'], desc_end, f['limit'], exports, blocks, f['stock_os'],
                              len(GUI_ENTRIES))
            renderer = -(-part['end'] // 4) * 4
            size = renderer_bytes(display) + display['frame_bytes']
            if renderer + size > f['limit']:
                raise Refused(17)
        except Refused as error:
            why = error.reason
    if why:
        return dict(result, why=why)
    state = next(a for a, _n, p in part['blocks'] if p == DISPLAY_STATE)
    return dict(result, display='part', part=part, state=state, renderer=(renderer, size),
                gui_bytes=renderer + size - part['at'], end=renderer + size)


def place_part(part, at, limit, exports, blocks, stock_os, entries_needed):
    """A part (AUDP or GUIP) at the first address from `at` aligned as it asks, its request
    blocks [(purpose, bytes, alignment)] after it, all below `limit`; fix-ups applied.
    Returns at, image, bss, blocks [(address, bytes, purpose)], entries (addresses), end.
    Raises Refused (13-17)."""
    if len(part) < PART.size:
        raise Refused(13)
    image_bytes, bss, align, entry_table, entry_count, import_count, fixup_count, fixup_bytes = PART.unpack_from(part)
    images_at = entry_table + 4 * entry_count
    imports_at = images_at + image_bytes + (-image_bytes % 4)
    fixups_at = imports_at + 4 * import_count
    if not power_of_two(align, LINE, MAX_ALIGN) or entry_table < PART.size or entry_table % 4 or entry_table > 256 or \
            not entries_needed <= entry_count <= 8 or not image_bytes or image_bytes >= 1 << 24 or bss >= 1 << 28 or \
            fixup_count > MAX_FIXUPS or import_count > 64 or fixup_bytes < FIXUP.size or fixup_bytes % 4 or \
            fixup_bytes > 64 or fixups_at + fixup_bytes * fixup_count != len(part):
        raise Refused(13)
    entries = struct.unpack_from(f'<{entry_count}I', part, entry_table)
    if any(e >= image_bytes or e & 1 for e in entries):
        raise Refused(13)
    imports = struct.unpack_from(f'<{import_count}I', part, imports_at)
    if any(i >= len(exports) for i in imports):
        raise Refused(16)
    align = max([align] + [a for _p, _n, a in blocks])
    start = -(-at // align) * align
    cursor, placed = start + image_bytes + bss, []
    for purpose, bytes_, alignment in blocks:
        address = -(-cursor // alignment) * alignment
        placed.append((address, bytes_, purpose))
        cursor = address + bytes_
    calls_out = sum(1 for k in range(fixup_count)
                    if FIXUP.unpack_from(part, fixups_at + k * fixup_bytes)[1:3] in ((CALL, BASE_IMPORT), (CALL, BASE_ABSOLUTE)))
    veneer_at = -(-cursor // 4) * 4
    if veneer_at + VENEER_BYTES * calls_out > limit:
        raise Refused(17)
    image = bytearray(part[images_at:images_at + image_bytes])
    veneers = bytearray()
    for k in range(fixup_count):
        offset, kind_, base, index, addend = FIXUP.unpack_from(part, fixups_at + k * fixup_bytes)
        width = 4 if kind_ in (WORD, CALL) else 2
        if kind_ not in (WORD, LOW, HIGH, CALL) or offset + width > image_bytes or (kind_ != WORD and offset & 1):
            raise Refused(14)
        if base == BASE_PART and addend <= image_bytes + bss:
            value = start + addend
        elif base == BASE_IMPORT and index < import_count:
            value = exports[imports[index]] + addend
        elif base == BASE_REQUEST and index < len(placed) and addend <= placed[index][1]:
            value = placed[index][0] + addend
        elif base == BASE_ABSOLUTE and stock_os:
            value = addend
        else:
            raise Refused(14)
        value &= 0xffffffff
        if kind_ == WORD:
            struct.pack_into('<I', image, offset, value)
        elif kind_ == LOW:
            struct.pack_into('<H', image, offset, value & 0xffff)
        elif kind_ == HIGH:
            struct.pack_into('<H', image, offset, value >> 16)
        else:
            if struct.unpack_from('<H', image, offset)[0] & 0xff00 not in (0xe200, 0xe300):
                raise Refused(14)
            if not encode_call(image, offset, start, value):
                if base not in (BASE_IMPORT, BASE_ABSOLUTE):
                    raise Refused(15)
                # Beyond a call's reach from where the heap put the part: through a veneer.
                here = veneer_at + len(veneers)
                veneers += struct.pack('<5H', 0xe14a, value >> 16, 0xe10a, value & 0xffff, 0x0052)
                encode_call(image, offset, start, here)
    return dict(at=start, image=bytes(image), bss=bss, blocks=placed, entries=[start + e for e in entries], end=cursor,
                veneers=bytes(veneers))


NUMBER = re.compile(rb'[0-9]{1,3}')


def parse_index(data, slots=SLOTS):
    """machines.txt as the device reads it: lines `<id> <engine> <page> on|off` (spaces or
    tabs between, LF or CRLF, blank lines skipped). Returns (slots, problems): slots
    [(line, id, engine, page, on)] in order, at most `slots` (an off line takes a slot: its
    machine is registered silent and never read); problems [(line, 'malformed' |
    'duplicate' | 'no free slot')], or [(0, 'too long')] for an index over INDEX_BYTES."""
    if len(data) > INDEX_BYTES:
        return [], [(0, 'too long')]
    enabled, problems, seen = [], [], set()
    for number, raw in enumerate(data.split(b'\n'), 1):
        line = (raw[:-1] if raw.endswith(b'\r') else raw).strip(b' \t')
        if not line:
            continue
        tokens = re.split(rb'[ \t]+', line)
        if len(tokens) != 4 or not ID.fullmatch(tokens[0].decode('latin-1')) or tokens[3] not in (b'on', b'off') or \
                not all(NUMBER.fullmatch(t) and 1 <= int(t) <= 255 for t in tokens[1:3]):
            problems.append((number, 'malformed'))
            continue
        id = tokens[0].decode('ascii')
        if id in seen:
            problems.append((number, 'duplicate'))
            continue
        seen.add(id)
        if len(enabled) == slots:
            problems.append((number, 'no free slot'))
            continue
        enabled.append((number, id, int(tokens[1]), int(tokens[2]), tokens[3] == b'on'))
    return enabled, problems


def write_index(lines):
    """machines.txt from (id, engine, page, enabled) rows."""
    text = ''.join(f'{id} {engine} {page} {"on" if on else "off"}\n' for id, engine, page, on in lines)
    require(parse_index(text.encode('ascii'))[1] == [], 'Malformed index')
    return text.encode('ascii')


def artwork(m):
    """A machine's display record names: its artwork ID stem, its artwork file and flags
    (generate_screen's Machine, for a synth)."""
    return m.prefix, f'{m.native_name}.svg', PERCENT_SENDS if getattr(m, 'sdk', (1, 0)) >= (1, 15) else 0


def gui_requests(m):
    """The GUI part's request blocks: its display state (resources.display.stateBytes), then
    with track control its states: a copy per track (16, aux tracks included), or one for a
    unique machine, each rounded up to its alignment."""
    display = m.definition['resources']['display']
    blocks = [(DISPLAY_STATE, display['stateBytes'], display['stateAlignment'])]
    control = m.definition['resources'].get('trackControl') if m.kind == 'synth' else None
    if control:
        align = control['stateAlignment']
        stride = -(-control['stateBytes'] // align) * align
        blocks.append((CONTROL_STATE, (1 if control.get('unique') else 16) * stride, align))
    return blocks


# L2PL 1.0 (the audio part's on-chip-loader blob): blob bytes, then the counts of segments,
# entries, patches, table addresses and part halves; then those rows, 32-bit words each.
L2PL = struct.Struct('<6I')
L2PL_LIMITS = dict(segments=64, entries=16, patches=4096, addresses=1024)  # l2_loader.hpp kMax*


def encode_l2pl(blob, address, image_bytes):
    """L2PL 1.0 from a blob record (tooling/l2_loader.py finalize) of the part's own link at
    `address`, every address in it made part-relative, for the part placed anywhere:
    segments (part offset of the source, bytes, blob offset), entries (part offsets of the
    vtable word and of the function it names, blob offset), patches (blob offset, halfword)
    and table addresses (blob offset, high, blob target) as finalize gives them, and part
    halves (blob offset, high, part offset): a veneer's immediates when it jumps into the
    part (into its code left in DDR), which the device resolves at the part's address. A
    veneer out of the part (stock, the base's exports) keeps its absolute target."""
    inside = lambda a, n: address <= a and a + n <= address + image_bytes
    require(all(inside(s, n) for s, n, _o in blob['segments']), 'L2PL: a segment outside the part')
    require(all(inside(w, 4) and inside(o, 2) for w, o, _x in blob['entries']), 'L2PL: an entry outside the part')
    first = -(-blob['code_bytes'] // 4) * 4   # finalize's veneers: after the code, P2.H, hi, P2.L, lo, JUMP (P2)
    patches, halves = dict(blob['patches']), []
    for n in range(blob['veneers']):
        at = first + l2_loader.VENEER_BYTES * n
        target = patches[at + 2] << 16 | patches[at + 6]
        require(patches[at] == l2_loader.VENEER[0] and patches[at + 4] == l2_loader.VENEER[2], 'L2PL: not a veneer')
        if inside(target, 2):
            halves += [(at + 2, 1, target - address), (at + 6, 0, target - address)]
            del patches[at + 2], patches[at + 6]
    rows = dict(segments=[(s - address, n, o) for s, n, o in blob['segments']],
                entries=[(w - address, o - address, x) for w, o, x in blob['entries']],
                patches=sorted(patches.items()), addresses=list(blob['addresses']))
    require(all(len(rows[k]) <= n for k, n in L2PL_LIMITS.items()) and
            len(rows['patches']) + len(halves) <= L2PL_LIMITS['patches'], 'L2PL: over the loader\'s limits')
    out = L2PL.pack(blob['bytes'], *(len(rows[k]) for k in ('segments', 'entries', 'patches', 'addresses')), len(halves))
    for k in ('segments', 'entries', 'patches', 'addresses'):
        out += b''.join(struct.pack(f'<{len(r)}I', *r) for r in rows[k])
    return out + b''.join(struct.pack('<3I', *h) for h in halves)


def decode_l2pl(data, at):
    """The blob record L2PL resolves to for a part placed at `at` (as the device does,
    loadable.cpp.in l2_prepare), in finalize's shape: bytes, segments, entries, patches
    (part halves included, sorted) and addresses."""
    total, *counts = L2PL.unpack_from(data)
    rows, offset = [], L2PL.size
    for count, width in zip(counts, (3, 3, 2, 3, 3)):
        rows.append([struct.unpack_from(f'<{width}I', data, offset + 4 * width * i) for i in range(count)])
        offset += 4 * width * count
    require(offset == len(data), 'L2PL: its length is not its rows\'')
    segments, entries, patches, addresses, halves = rows
    patches = patches + [(o, (at + p) >> 16 if high else (at + p) & 0xffff) for o, high, p in halves]
    return dict(bytes=total, segments=[(at + s, n, o) for s, n, o in segments],
                entries=[(at + w, at + o, x) for w, o, x in entries], patches=sorted(patches), addresses=addresses)


def voice_record(m, part):
    """The descriptor's voice record (VOICE) for a synth's linked audio part: its declared
    voice and shared sizes and capacity, and what its voice unit computes from the compiled
    types (loaded_voice.cpp.in voice_layout): the voice's zeroed prefix and the shared
    state's alignment."""
    resources = m.definition['resources']
    symbol = part['symbols'].get(f'{m.prefix}_voice_layout')
    require(symbol is not None, f'{m.id}: its audio part has no voice layout')
    zeroed, shared_align = struct.unpack_from('<2I', part['linked'], symbol['value'] - part['address'])
    return (resources['voiceBytes'], resources['voiceAlignment'], zeroed, resources['voiceCapacity'],
            resources['sharedBytes'], shared_align)


def pack_machine(m, part, gui=None, l2=None, voice=None):
    """A machine's file from its linked audio part and, when given, its GUI part and its
    on-chip-loader blob (L2PL, encode_l2pl) (CONT added by the package). `voice`: the voice
    record, else the linked part's (voice_record)."""
    sections = [(b'IDNT', encode_idnt(m.native_name)),
                (b'DESC', encode_desc(m.definition, artwork=artwork(m) if gui else None,
                                      voice=voice or voice_record(m, part))),
                # The GUI part's own blocks first (a display drawing on the voice unit links its voice
                # array and shared state), in its link's order, which its fix-ups index; then the display state.
                (b'REQS', encode_reqs(part['requests'], gui=[*gui['requests'], *gui_requests(m)] if gui else ())),
                (b'NEED', encode_strings(needs(m, part))), *([(b'GUIP', encode_part(gui))] if gui else []),
                (b'AUDP', encode_part(part)), *([(b'L2PL', l2)] if l2 else []),
                (b'META', encode_meta({'name': getattr(m, 'name', m.id), 'description': getattr(m, 'description', ''),
                                       'packer': 'open-xy tooling/loadable.py', 'abi': f'{ABI_MAJOR}.{ABI_MINOR}'}))]
    return pack(m.id, sections, flags=HAS_GUI_PART if gui else 0)


def without_gui(data, id=None, name=None):
    """The file without its GUI part (header flag cleared), optionally under another ID and
    display name: what a runtime that does not read GUIP sees; a test file for the
    generic page."""
    fields = unpack(data)
    sections = [s for s in fields.pop('sections') if s[0] != b'GUIP']
    if name:
        sections = [(b'IDNT', encode_idnt(name), w) if t == b'IDNT' else (t, d, w) for t, d, w in sections]
    return pack(sections=sections, **dict(fields, id=id or fields['id'], flags=fields['flags'] & ~HAS_GUI_PART))


def link_body(directory, tools, execute, m, objects, address, room, exports, gui_objects=(), gui_room=0, l2=None):
    """The machine's file, linked against module.elf's symbols: its audio part from
    `objects` and, from `gui_objects`, its GUI part (the display unit); a summary; its audio
    image as linked at `address` (for the stack bound). Checks that the reference loader
    placing each part at `address` reproduces its link there, blocks included. `l2`, when
    given, makes the part's on-chip-loader blob from its link: l2(name of the part's link,
    address) gives a blob record (tooling/l2_loader.py finalize) and its report."""
    directory = Path(directory)
    part = link_part(directory, tools, execute, f'{m.id}.loadable', [directory / o for o in objects],
                     directory / 'module.elf', address, room, exports, [f'{m.prefix}_{e}' for e in ENTRIES])
    gui = link_part(directory, tools, execute, f'{m.id}.gui', [directory / o for o in gui_objects],
                    directory / 'module.elf', address, gui_room, exports,
                    gui_entries(m)) if gui_objects else None
    blob, l2_report = l2(f'{m.id}.loadable.{address:x}', address) if l2 else (None, None)
    data = pack_machine(m, part, gui, encode_l2pl(blob, address, len(part['image'])) if blob else None)
    placed = place(data, address, address + room + len(data) + 2 * LINE, exports, m.id)
    require(placed['at'] == address and placed['image'] == part['linked'] and
            [b[0] for b in placed['blocks']] == part['block_starts'], f'{m.id}: placing the file does not reproduce the link')
    summary = dict(image_bytes=len(part['image']), bss_bytes=part['bss'], align=part['align'],
                   requests=[dict(purpose=p, bytes=n, align=a) for p, n, a in part['requests']],
                   imports=[EXPORT_NAMES[i] for i in part['imports']], file_bytes=len(data),
                   fixups=len(part['fixups']), used_bytes=placed['end'] - address,
                   pool_bytes=pool_bytes(voice_record(m, part)))
    if l2_report:
        summary['l2'] = l2_report
    if gui:
        f = checked(data, address, address + 0x1000000, m.id)
        blocks = [(p, n, a) for role, p, n, a in f['requests'] if role == ROLE_GUI]
        shown = place_part(f['sections'][b'GUIP'], address, address + 0x1000000, exports, blocks, f['stock_os'],
                           len(GUI_ENTRIES))
        require(shown['at'] == address and shown['image'] == gui['linked'],
                f'{m.id}: placing the GUI part does not reproduce its link')
        drawn = place_gui(data, address, address + 0x1000000, exports, m.id)
        require(drawn['display'] == 'part', f'{m.id}: the GUI role would not draw its GUI part '
                f'({DISPLAY_REASONS.get(drawn["why"])})')
        summary['gui'] = dict(image_bytes=len(gui['image']), bss_bytes=gui['bss'], align=gui['align'],
                              imports=[EXPORT_NAMES[i] for i in gui['imports']], fixups=len(gui['fixups']),
                              state_bytes=gui_requests(m)[0][1], renderer_bytes=drawn['renderer'][1],
                              used_bytes=drawn['gui_bytes'], desc_bytes=len(f['desc']))
    (directory / f'{m.id}{EXTENSION}').write_bytes(data)
    return data, part['linked'], summary

