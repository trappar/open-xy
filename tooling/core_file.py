"""Feasibility (open-xy#36): an Open-XY build split into a boot stub built into the image and a core file.

    python -m tooling.core_file --build <build> --stock-os <os.ldr> --out <dir>

<build> is an `sdk.py build` output; its analysis/ holds the linked module and the edits the build made (a loadable
machine's area already ends below the stub: tooling/loadable.py AREA_SYMBOLS). Writes:

- <dir>/candidate/os.ldr: stock with the edits that must stay built in (KEPT: the heap reservation, the GUI log
  sink, the MTP allowlist texts), each L1 instruction-memory hook pointed at the stub's trampoline for it
  (TRAMPOLINES), the stub's two entry calls (ENTRIES) and one loader record holding the stub
  (sdk/platform/opxy-1.2.1/core_stub.cpp, linked on its own at STUB_BASE);
- <dir>/candidate/open-xy/core.xymod: a kind-7 file, its CORE section the module's image (byte for byte the
  build's) with the trampolines' targets, its PTCH section every other edit the build made (byte for byte);
- the build's content/ and machine files beside them, and <dir>/core.json, what went where.

No device operations.
"""
import argparse
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from .firmware import absolute_call
from .formats import elf32, header, ldr, mapped_offset, require, sha
from .loadable import CRITICAL, STOCK_OS, encode_idnt, pack, unpack
from .native import compile_cxx, compiler_paths
from .pipeline import ROOT, config, read, resolve_toolchain, tool_paths
from .runtime_patch import PTCH_WORD, decode_ptch, encode_ptch

KIND_CORE = 7
STUB_ABI = 1
CORE_WORD = 1 << 8 | CRITICAL  # CORE 1.0, critical
SOURCE = 'sdk/platform/opxy-1.2.1/core_stub.cpp'
STUB_BYTES = 0x4000  # the reservation's last 16 KiB before the relocated stock tables
STAGE = 0x100000  # the stub reads the file into the 1 MiB below itself (core_stub.cpp kStage)
FILE = 'open-xy/core.xymod'
# Where each role enters the stub: the audio role's "init command handler" timing call (CALL.A 8d5be50c, the
# string in R0) and the GUI role's load of R0 that follows its file system's start (both paths reach it).
ENTRIES = ((0x8c0b9f10, '00de5b8d0ce50000', 'core_stub_audio'), (0x8c0b8480, '00da008438eb0000', 'core_stub_gui'))
# Stock code the cores' edits must run before: L1 instruction memory takes no core stores.
L1 = (0x11a00000, 0x11a0c000)
# An L1 hook's module handler -> the stub's trampoline for it, and the trampoline's slot in CORE.
TRAMPOLINES = {'sdk_lfo_audio': ('core_stub_lfo', 0)}
SLOTS = 1


def stub_base(profile):
    return profile['module_base'] + profile['reserved_bytes'] - profile['table_bytes'] - STUB_BYTES


def kept(patch):
    """An edit the image keeps: one that acts before the stub runs, or data with no code behind it."""
    return patch['kind'] in ('heap', 'text') or (patch['kind'] == 'limit' and patch['address'] == '0x8400ea65')


def linker_script(base):
    return f"""OUTPUT_ARCH(bfin)
ENTRY(core_stub_audio)
MEMORY {{ STUB (rwx) : ORIGIN = {base:#x}, LENGTH = {STUB_BYTES:#x} }}
SECTIONS {{
  __core_stub_start = ORIGIN(STUB);
  .text : {{ *(.text .text.*) }} > STUB
  .rodata : ALIGN(4) {{ *(.rodata .rodata.*) }} > STUB
  .data : ALIGN(4) {{ *(.data .data.* .sdata .sdata.*) }} > STUB
  .bss : ALIGN(4) {{ *(.bss .bss.* .sbss .sbss.* COMMON) }} > STUB
  __core_stub_end = .;
  .init_array : {{ *(.init_array .init_array.* .ctors .ctors.*) }}
  /DISCARD/ : {{ *(.comment .note* .eh_frame .eh_frame_hdr) }}
  ASSERT(SIZEOF(.init_array) == 0, "No static constructors")
}}
"""


def link_stub(base, toolchain=None, compiler=None):
    """The stub's bytes from STUB_BASE to its end (zeroed state included) and its symbols."""
    binutils, gcc = resolve_toolchain(toolchain, compiler)
    tools, cxx = tool_paths(binutils), compiler_paths(gcc)['cxx']
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        obj = compile_cxx(cxx, tools['as'], SOURCE, work / 'core_stub.o')
        (work / 'stub.ld').write_text(linker_script(base), encoding='ascii')
        linked = subprocess.run([str(tools['ld']), '-T', 'stub.ld', '-Map=stub.map', '-o', 'stub.elf', obj.name],
                                cwd=work, stderr=subprocess.STDOUT, stdout=subprocess.PIPE, text=True, timeout=60)
        require(linked.returncode == 0, 'The stub does not link on its own: ' + linked.stdout)
        sections, symbols = elf32(read(work / 'stub.elf'))
        disassembly = subprocess.check_output([str(tools['objdump']), '-d', 'stub.elf'], cwd=work, text=True)
    end = symbols['__core_stub_end']['value']
    require(symbols['__core_stub_start']['value'] == base and base < end <= base + STUB_BYTES, 'Stub outside its room')
    image = bytearray(end - base)
    for name, s in sections.items():
        if s['flags'] & 2 and s['size']:
            require(name in ('.text', '.rodata', '.data', '.bss'), 'Unexpected stub section ' + name)
            if s['type'] != 8:
                image[s['address'] - base:s['address'] - base + s['size']] = s['data']
    return bytes(image), {k: v['value'] for k, v in symbols.items()}, disassembly


def build_report(build):
    analysis = Path(build) / 'analysis'
    report = json.loads(read(analysis / 'compile-report.json'))
    _sections, symbols = elf32(read(analysis / 'module.elf'))
    return report, read(analysis / 'module.bin'), {k: v['value'] for k, v in symbols.items()}


def split(stock, profile, report, module, module_symbols, stub, stub_symbols):
    """(stub image os.ldr, core file, summary) from a build's report and module and the linked stub."""
    require(sha(stock) == profile['stock_sha256'], 'Expected exact decrypted stock OP-XY 1.2.1')
    base, low = stub_base(profile), profile['module_base']
    require(report['sizes']['initialized_bytes'] == len(module), 'Module bytes differ from the report')
    require(low + report['sizes']['allocated_span_bytes'] <= base - STAGE,
            'The module reaches the room the stub reads the core file into')
    if report.get('loadable'):
        area = report['loadable']['area']
        require(area['address'] + area['bytes'] <= base,
                'The loadable area reaches the stub')
    require(not any(p['kind'] == 'move' and p['after'] != p['before'] for p in report['patches']),
            'fast_memory moves act before any file can be read: not supported')
    blocks = ldr(stock)
    image = bytearray(stock)
    keep, moved, retargeted, slots = [], [], [], [0] * SLOTS
    for patch in report['patches']:
        before, after = bytes.fromhex(patch['before']), bytes.fromhex(patch['after'])
        if after == before:
            continue
        address = int(patch['address'], 16)
        if L1[0] <= address < L1[1]:
            handler = next((name for name, value in module_symbols.items()
                            if name in TRAMPOLINES and patch['kind'] == 'hook' and patch['length'] == 8 and
                            after == absolute_call(value)), None)
            require(handler is not None, f'L1 edit at {address:#x} has no stub trampoline')
            trampoline, slot = TRAMPOLINES[handler]
            after = absolute_call(stub_symbols[trampoline])
            slots[slot] = module_symbols[handler]
            retargeted.append(dict(address=patch['address'], handler=handler, trampoline=trampoline))
        elif not kept(patch):
            require(0x80000000 <= address and address + len(before) <= 0x90000000 and
                    not (address < low + profile['reserved_bytes'] and low < address + len(before)),
                    f'Edit at {address:#x} outside DDR or inside the reservation')
            moved.append((address, before, after))
            continue
        offset = mapped_offset(blocks, address, len(before))
        require(stock[offset:offset + len(before)] == before, 'Patch preimage mismatch')
        image[offset:offset + len(after)] = after
        keep.append(dict(address=patch['address'], kind=patch['kind'], length=len(before), name=patch.get('name', '')))
    for site, before, symbol in ENTRIES:
        before = bytes.fromhex(before)
        require(not any(a < site + 8 and site < a + len(b) for a, b, _ in moved), 'An edit overlaps a stub entry')
        offset = mapped_offset(blocks, site, len(before))
        require(stock[offset:offset + len(before)] == before, f'Unexpected stock bytes at the stub entry {site:#x}')
        image[offset:offset + 8] = absolute_call(stub_symbols[symbol])
        keep.append(dict(address=f'{site:#x}', kind='hook', length=8, name='Stub entry: ' + symbol))
    # One record at the stub's address before FINAL, after stock's zero fill of the heap (which covers it).
    first, final = blocks[0], blocks[-1]
    at = final['offset']
    candidate = bytes(image[:at]) + header(4, base, len(stub), 0) + stub + bytes(image[at:])
    candidate = header(0x5004, first['target'], 0, len(candidate) - 16) + candidate[16:]
    result = ldr(candidate)
    require(len(result) == len(blocks) + 1 and candidate[-16:] == stock[-16:], 'Record count or FINAL changed')
    fill = [b for b in blocks if b['fill'] and b['target'] <= base and base + len(stub) <= b['target'] + b['count']]
    require(len(fill) == 1 and fill[0]['target'] == profile['heap_fill_base'], 'Stub not in the zero-filled heap')
    restored = bytearray(candidate[:at] + candidate[at + 16 + len(stub):])
    restored[:16] = stock[:16]
    for k in keep:
        offset = mapped_offset(blocks, int(k['address'], 16), k['length'])
        restored[offset:offset + k['length']] = stock[offset:offset + k['length']]
    require(bytes(restored) == stock, 'Unauthorized difference outside the kept edits and the stub')
    require(all(low <= s < low + len(module) for s in slots if s), 'A slot outside the core image')
    core = struct.pack('<4I', STUB_ABI, low, len(module), SLOTS) + struct.pack(f'<{SLOTS}I', *slots) + module
    data = pack('core', [(b'IDNT', encode_idnt('Open-XY core')), (b'CORE', core, CORE_WORD),
                         (b'PTCH', encode_ptch(moved), PTCH_WORD)], kind=KIND_CORE)
    sections = {t: d for t, d, _ in unpack(data)['sections']}
    require(decode_ptch(sections[b'PTCH']) == moved and sections[b'CORE'][16 + 4 * SLOTS:] == module, 'Round trip')
    require(len(data) <= STAGE, 'Core file larger than the room the stub reads it into')
    summary = dict(stub=dict(address=f'{base:#x}', bytes=len(stub), kept=keep, retargeted=retargeted),
                   core=dict(file_bytes=len(data), image_address=f'{low:#x}', image_bytes=len(module),
                             edits=len(moved), slots=[f'{s:#x}' for s in slots]))
    return candidate, data, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--build', required=True, type=Path)
    parser.add_argument('--stock-os', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--toolchain', type=Path)
    parser.add_argument('--compiler', type=Path)
    args = parser.parse_args(argv)
    profile = config()
    report, module, module_symbols = build_report(args.build)
    stub, stub_symbols, disassembly = link_stub(stub_base(profile), args.toolchain, args.compiler)
    image, core, summary = split(read(args.stock_os), profile, report, module, module_symbols, stub, stub_symbols)
    require(not args.out.exists(), f'{args.out} exists: give a fresh folder')
    candidate = args.out / 'candidate'
    shutil.copytree(args.build / 'candidate', candidate)
    (candidate / 'os.ldr').write_bytes(image)
    (candidate / FILE).write_bytes(core)
    (args.out / 'stub.txt').write_text(disassembly, encoding='utf-8')
    (args.out / 'core.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f"stub: {summary['stub']['bytes']} bytes at {summary['stub']['address']}, "
          f"{len(summary['stub']['kept'])} edits kept in the image")
    print(f"core: {summary['core']['file_bytes']} bytes, image {summary['core']['image_bytes']}, "
          f"{summary['core']['edits']} edits")


if __name__ == '__main__':
    main()
