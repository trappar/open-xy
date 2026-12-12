"""Loadable synths, standard version 3 (tooling/loadable.py): file, reference loader, index, glue."""
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import zlib

from tooling import loadable, startup

L = loadable
EXPORTS = [0x8d000100 + 0x10 * k for k in range(len(L.EXPORT_NAMES))]
# A voice record (DESC 1.4): 16-byte voices, 4-aligned, all zeroed, capacity 2, no shared state.
VOICE = (16, 4, 16, 2, 0, 4)


def machine(id='sift', is_loadable=True, resources=None):
    return SimpleNamespace(id=id, prefix=id, native_name=id, kind='synth', loadable=is_loadable,
                           definition={'parameters': [{'label': 'Harmonic', 'mapping': {'kind': 'linear'}},
                                                      {'label': 'Body', 'mapping': {'kind': 'enum', 'labels': ['Soft', 'Hard']}}],
                                       'resources': resources or {'outputPeakQ31': 5}})


def synthetic_part(fixups=None, imports=(L.EXPORT_NAMES.index('_memset'),)):
    """A 24-byte part by hand: a word to the part (+8) at 0, a low/high pair to request 1
    (+0x10) at 4/6, a word to import 0 at 8, a CALL to import 0 at 12, a CALL in the
    part's own code at 16 (needs nothing)."""
    image = bytearray(24)
    struct.pack_into('<HH', image, 12, 0xe300, 0)
    struct.pack_into('<HH', image, 16, 0xe300, 2)
    return dict(image=bytes(image), bss=32, align=32, entries=[0, 16], imports=list(imports),
                requests=[(L.VOICES, 40, 8), (L.SHARED, 64, 4)],
                fixups=fixups if fixups is not None else [(0, L.WORD, L.BASE_PART, 0, 8), (4, L.LOW, L.BASE_REQUEST, 1, 0x10),
                                                          (6, L.HIGH, L.BASE_REQUEST, 1, 0x10), (8, L.WORD, L.BASE_IMPORT, 0, 0),
                                                          (12, L.CALL, L.BASE_IMPORT, 0, 0)])


def synthetic_file(part=None, id='sift', drop=(), need=('memory.shared',), extra=(), **header):
    part = part or synthetic_part()
    sections = [(b'IDNT', L.encode_idnt('Sift', 'someone', 'MIT')), (b'DESC', L.encode_desc(machine().definition, voice=VOICE)),
                (b'REQS', L.encode_reqs(part['requests'])), (b'NEED', L.encode_strings(need)),
                (b'AUDP', L.encode_part(part)), (b'CONT', L.encode_cont({})), (b'META', L.encode_meta({'tags': 'bass'}))]
    return L.pack(id, [s for s in sections if s[0] not in drop] + list(extra), **header)


DISPLAY = {'stateBytes': 12, 'stateAlignment': 4, 'paths': 1, 'points': 2, 'nodes': 2, 'texts': 1, 'palette': 1}
ARTWORK = ('sift', 'sift.svg', 0)


def gui_part(fixups=None, imports=(L.EXPORT_NAMES.index('___divsi3'),), **fields):
    """A 16-byte GUI part by hand: three entries (0, 4, 8), a word to the part (+12) at 0,
    a CALL to import 0 at 8."""
    image = bytearray(16)
    struct.pack_into('<HH', image, 8, 0xe300, 0)
    return dict(dict(image=bytes(image), bss=8, align=32, entries=[0, 4, 8], imports=list(imports), requests=[],
                     fixups=fixups if fixups is not None else [(0, L.WORD, L.BASE_PART, 0, 12),
                                                               (8, L.CALL, L.BASE_IMPORT, 0, 0)]), **fields)


def gui_file(gui=None, display=DISPLAY, artwork=ARTWORK, state=True, guip_word=None, **header):
    """synthetic_file with a GUI part, its display record and its display state request."""
    definition = machine().definition
    definition['resources'] = dict(definition['resources'], display=display)
    part = synthetic_part()
    gui = gui or gui_part()
    sections = [(b'IDNT', L.encode_idnt('Sift')), (b'DESC', L.encode_desc(definition, artwork=artwork, voice=VOICE)),
                (b'REQS', L.encode_reqs(part['requests'], gui=[(L.DISPLAY_STATE, 12, 4)] if state else [])),
                (b'NEED', L.encode_strings(['memory.shared'])), (b'AUDP', L.encode_part(part)),
                (b'GUIP', L.encode_part(gui), *([guip_word] if guip_word is not None else []))]
    return L.pack('sift', sections, flags=L.HAS_GUI_PART, **header)


def refused(data, at=0x8d110000, end=0x8d200000, line='sift'):
    try:
        L.place(data, at, end, EXPORTS, line)
    except L.Refused as error:
        return error.reason
    return 0


class File(unittest.TestCase):
    def test_round_trip(self):
        content = {'display/sift.svg': b'<svg/>', 'presets/sift/a.json': b'{}\n'}
        data = L.with_content(synthetic_file(), content)
        fields = L.unpack(data)
        self.assertEqual((fields['id'], fields['abi'], fields['stock_os'], fields['kind'], fields['standard']),
                         ('sift', (L.ABI_MAJOR, L.ABI_MINOR), L.STOCK_OS, 1, 3))
        self.assertEqual([t for t, *_ in fields['sections']], [b'IDNT', b'DESC', b'REQS', b'NEED', b'AUDP', b'META', b'CONT'])
        sections = {t: (d, w) for t, d, w in fields['sections']}
        self.assertEqual(L.decode_cont(sections[b'CONT'][0]), content)
        self.assertEqual(L.decode_strings(sections[b'META'][0]), ['tags', 'bass'])
        self.assertEqual((sections[b'NEED'][1], sections[b'CONT'][1]), (L.CRITICAL | 0x100, 0x100))
        self.assertEqual(L.pack(sections=fields.pop('sections'), **fields), data)
        self.assertEqual(L.HEADER.size, 64)
        self.assertEqual(struct.unpack_from('<I', data, 8)[0], len(data))

    def test_reference_loader_binds_each_base(self):
        placed = L.place(synthetic_file(), 0x8d10fff1, 0x8d200000, EXPORTS, 'sift')
        at, image = placed['at'], placed['image']
        self.assertEqual(at, 0x8d110000)
        # part image 24 + bss 32 = 56; voices at 0x8d110038 (8-aligned), 40 bytes; shared at 0x8d110060
        self.assertEqual(placed['blocks'], [(0x8d110038, 40, L.VOICES), (0x8d110060, 64, L.SHARED)])
        self.assertEqual(placed['end'], 0x8d1100a0)
        self.assertEqual(struct.unpack_from('<I', image, 0)[0], at + 8)
        self.assertEqual(struct.unpack_from('<HH', image, 4), (0x0070, 0x8d11))
        memset = EXPORTS[L.EXPORT_NAMES.index('_memset')]
        self.assertEqual(struct.unpack_from('<I', image, 8)[0], memset)
        self.assertEqual(L.call_target(image, 12, at), memset)
        self.assertEqual(L.call_target(image, 16, at), at + 20)
        self.assertEqual((placed['entries'], placed['name'], placed['record_flag']), ([at, at + 16], 'Sift', 0))

    def test_refusals(self):
        good = synthetic_file()
        self.assertEqual(refused(good), 0)
        bad_crc = bytearray(good)
        bad_crc[-1] ^= 1
        cases = {
            2: good[:40], 3: good[:-4], 4: bytes(bad_crc), 5: synthetic_file(standard=4),
            6: synthetic_file(abi=(L.ABI_MAJOR + 1, 0)), 7: synthetic_file(abi=(L.ABI_MAJOR, L.ABI_MINOR + 1)),
            8: synthetic_file(device=b'OPZZ'), 9: synthetic_file(stock_os=0x00010205), 10: synthetic_file(kind=2),
            11: synthetic_file(id='karplus'), 12: synthetic_file(drop=(b'REQS',)),
            13: synthetic_file(synthetic_part() | dict(align=16)),
            14: synthetic_file(synthetic_part([(22, L.WORD, L.BASE_PART, 0, 0)])),
            16: synthetic_file(synthetic_part(imports=[len(L.EXPORT_NAMES)])),
            20: synthetic_file(extra=[(b'XTRA', b'', L.CRITICAL | 0x100)]),
            21: synthetic_file(need=('memory.shared', 'ui.shift-row')),
        }
        for reason, data in cases.items():
            self.assertEqual(refused(data), reason, L.REASONS[reason])
        # Exact match only (no compatibility before 1.0): an older minor is refused too.
        self.assertEqual(refused(synthetic_file(abi=(L.ABI_MAJOR, L.ABI_MINOR - 1))), 7)
        # The part, its blocks (0xa0 bytes) and a veneer's room for its one call out (10 bytes).
        self.assertEqual(refused(good, end=0x8d110000 + 0xaa), 0)
        self.assertEqual(refused(good, end=0x8d110000 + 0xa9), 17)  # the heap block would be too small
        self.assertEqual(refused(synthetic_file(synthetic_part([(0, L.WORD, L.BASE_REQUEST, 2, 0)]))), 14)
        self.assertEqual(refused(synthetic_file(synthetic_part([(0, L.WORD, L.BASE_PART, 0, 999)]))), 14)
        self.assertEqual(refused(synthetic_file(synthetic_part([(0, L.CALL, L.BASE_PART, 0, 0)]))), 14)
        self.assertEqual(refused(synthetic_file(synthetic_part([(12, L.WORD, L.BASE_ABSOLUTE, 0, 0)]), stock_os=0)), 14)
        self.assertEqual(refused(synthetic_file(stock_os=0)), 0)
        # Evolution: an unknown non-critical section, or a known one at a newer major, is skipped;
        # a critical one at a newer major refuses; records may grow (size-prefixed).
        self.assertEqual(refused(synthetic_file(extra=[(b'XTRA', b'1234', 0x100)])), 0)
        self.assertEqual(refused(synthetic_file(drop=(b'NEED',), extra=[(b'NEED', b'', 0x200)])), 0)
        self.assertEqual(refused(synthetic_file(drop=(b'NEED',), extra=[(b'NEED', b'', L.CRITICAL | 0x200)])), 20)
        self.assertEqual(refused(synthetic_file(drop=(b'DESC',), extra=[(b'DESC', b'', L.CRITICAL | 0x200)])), 20)
        part = synthetic_part()
        grown = L.encode_part(part)
        image = grown[L.PART.size + 8:]
        grown = struct.pack('<8I', 24, 32, 32, 40, 2, 1, 0, 16) + bytes(8) + struct.pack('<2I', 0, 16) + image[:24] + \
            struct.pack('<I', part['imports'][0])
        self.assertEqual(refused(synthetic_file(drop=(b'AUDP',), extra=[(b'AUDP', grown)])), 0)
        reqs = struct.pack('<2I', 2, 20) + L.REQUEST.pack(1, 1, 0, 40, 8, 0) + bytes(4) + L.REQUEST.pack(1, 2, 0, 64, 4, 0) + bytes(4)
        self.assertEqual(refused(synthetic_file(drop=(b'REQS',), extra=[(b'REQS', reqs)])), 0)

    def test_call_reach(self):
        image = bytearray(struct.pack('<HH', 0xe200, 0))
        self.assertTrue(L.encode_call(image, 0, 0x01000000, 0x01000000 + (1 << 24) - 2))
        self.assertEqual(L.call_target(image, 0, 0x01000000), 0x01000000 + (1 << 24) - 2)
        self.assertFalse(L.encode_call(image, 0, 0x01000000, 0x01000000 + (1 << 24)))
        self.assertFalse(L.encode_call(bytearray(4), 0, 0, 2))


class L2Part(unittest.TestCase):
    """L2PL: a part's on-chip-loader blob, made part-relative from its link and resolved where the part is placed."""
    LINKED, IMAGE = 0x8d300000, 0x2000

    def blob(self, veneers):
        # finalize's shape: 0x100 code bytes, then a veneer per target (P2.H, hi, P2.L, lo, JUMP (P2)).
        patches = [(0x10, 0xe300), (0x12, 0x40)]
        for n, target in enumerate(veneers):
            at = 0x100 + 10 * n
            patches += [(at, 0xe14a), (at + 2, target >> 16), (at + 4, 0xe10a), (at + 6, target & 0xffff),
                        (at + 8, 0x0052)]
        return dict(bytes=0x140, code_bytes=0x100, veneers=len(veneers), patches=sorted(patches),
                    segments=[(self.LINKED + 0x40, 0x100, 0), (self.LINKED + 0x1800, 0x20, 0x120)],
                    entries=[(self.LINKED + 0x1900, self.LINKED + 0x60, 0x20)], addresses=[(0x30, 1, 0x120)])

    def test_resolved_where_the_part_is_placed(self):
        stock, inside = 0x8d4dd728, self.LINKED + 0x800   # a veneer to stock, one into the part's DDR code
        data = L.encode_l2pl(self.blob([stock, inside]), self.LINKED, self.IMAGE)
        placed = 0x8c0e1ca0
        got = L.decode_l2pl(data, placed)
        self.assertEqual(got['segments'], [(placed + 0x40, 0x100, 0), (placed + 0x1800, 0x20, 0x120)])
        self.assertEqual(got['entries'], [(placed + 0x1900, placed + 0x60, 0x20)])
        self.assertEqual(got['addresses'], [(0x30, 1, 0x120)])
        want = dict(self.blob([stock, placed + 0x800])['patches'])
        self.assertEqual(dict(got['patches']), want)
        # Placed where it was linked, it is the blob finalize made.
        same = L.decode_l2pl(data, self.LINKED)
        self.assertEqual(same['patches'], self.blob([stock, inside])['patches'])

    def test_refused(self):
        blob = self.blob([])
        blob['segments'] = [(self.LINKED + self.IMAGE - 0x10, 0x20, 0)]
        with self.assertRaises(ValueError):
            L.encode_l2pl(blob, self.LINKED, self.IMAGE)
        blob = self.blob([])
        blob['entries'] = [(self.LINKED - 4, self.LINKED, 0)]
        with self.assertRaises(ValueError):
            L.encode_l2pl(blob, self.LINKED, self.IMAGE)

    def test_runtime_reads_it(self):
        text = (Path(L.__file__).parents[1] / 'sdk/platform/opxy-1.2.1' / L.TEMPLATE).read_text(encoding='utf-8')
        prepare = text[text.index('u32 l2_prepare('):text.index('// The frame\'s bytes')]
        # The record's own length, every part offset inside the image, the blob numbered by the slot.
        self.assertIn('n != 24 + 12 * (segments + entries + addresses + halves) + 8 * patches', prepare)
        self.assertIn('*b = {s.engine, 0, get32(d)', prepare)
        self.assertEqual(L.KNOWN[b'L2PL'], (1, 0, False))
        self.assertIn('"L2PL"', text)


class GuiPart(unittest.TestCase):
    def test_round_trip(self):
        data = gui_file()
        fields = L.unpack(data)
        self.assertEqual(fields['flags'], L.HAS_GUI_PART)
        sections = {t: (d, w) for t, d, w in fields['sections']}
        self.assertEqual(sections[b'GUIP'], (L.encode_part(gui_part()), 0x100))  # 1.0, not critical
        self.assertEqual(sections[b'DESC'][1], L.CRITICAL | 0x104)  # DESC 1.4: the voice record
        display = L.decode_desc(sections[b'DESC'][0])['display']
        self.assertEqual({k: display[k] for k in L.DISPLAY_LIMITS}, {k: DISPLAY[k] for k in L.DISPLAY_LIMITS})
        self.assertEqual((display['stem'], display['asset'], display['frame_bytes']), ('sift', 'sift.svg', 20 + 56 + 36 + 32))
        self.assertEqual(L.pack(sections=fields.pop('sections'), **fields), data)
        plain = L.unpack(L.without_gui(data, 'plain', 'Plain'))
        self.assertEqual((plain['id'], plain['flags']), ('plain', 0))
        self.assertNotIn(b'GUIP', [t for t, *_ in plain['sections']])
        self.assertEqual(L.decode_strings(b'\1\0\0\0' + dict((t, d) for t, d, _w in plain['sections'])[b'IDNT'])[0], 'Plain')

    def test_reference_loader_places_the_gui_part(self):
        data = gui_file()
        placed = L.place_gui(data, 0x8d110001, 0x8d200000, EXPORTS, 'sift')
        desc = dict((t, d) for t, d, _w in L.unpack(data)['sections'])[b'DESC']
        self.assertEqual((placed['display'], placed['why'], placed['desc_at']), ('part', 0, 0x8d110004))
        part = placed['part']
        at = -(-(0x8d110004 + len(desc)) // 32) * 32
        self.assertEqual(part['at'], at)
        self.assertEqual(part['entries'], [at, at + 4, at + 8])
        self.assertEqual(struct.unpack_from('<I', part['image'], 0)[0], at + 12)
        self.assertEqual(L.call_target(part['image'], 8, at), EXPORTS[L.EXPORT_NAMES.index('___divsi3')])
        self.assertEqual(placed['state'], at + 16 + 8)  # after image and bss
        self.assertEqual(part['blocks'], [(at + 24, 12, L.DISPLAY_STATE)])
        size = L.renderer_bytes(DISPLAY) + L.frame_bytes(DISPLAY)
        self.assertEqual(placed['renderer'], (at + 36, size))
        self.assertEqual((placed['end'], placed['gui_bytes']), (at + 36 + size, 36 + size))
        # The audio role places the same file's audio part as before.
        self.assertEqual(L.place(data, 0x8d110000, 0x8d200000, EXPORTS, 'sift')['at'], 0x8d110000)

    def test_gui_role_reads_only_its_sections(self):
        # The GUI role reads the header, the table and the file up to its last section; the
        # packer writes GUIP before AUDP, so the audio part and CONT stay unread (https://github.com/trappar/xy-forever/issues/69).
        m = machine(resources={'outputPeakQ31': 5, 'display': DISPLAY})
        order = [t for t, *_ in L.unpack(L.pack_machine(m, synthetic_part(), gui_part(), voice=VOICE))['sections']]
        self.assertLess(order.index(b'GUIP'), order.index(b'AUDP'))
        data = L.with_content(L.pack('sift', [s for s in L.unpack(gui_file())['sections'] if s[0] != b'AUDP'] +
                                     [s for s in L.unpack(gui_file())['sections'] if s[0] == b'AUDP'],
                                     flags=L.HAS_GUI_PART), {'display/sift.svg': b'<svg/>' * 100})
        prefix = L.gui_prefix(data)
        sections = {t: d for t, d, _w in L.unpack(data)['sections']}
        self.assertNotIn(sections[b'AUDP'], prefix)
        self.assertIn(sections[b'GUIP'], prefix)
        self.assertLess(len(prefix), len(data) - len(sections[b'CONT']))
        # So it checks no CRC: a damaged audio part still draws its page; the audio role refuses it.
        damaged = bytearray(data)
        damaged[len(data) - 8] ^= 1
        self.assertEqual(L.place_gui(bytes(damaged), 0x8d110001, 0x8d200000, EXPORTS, 'sift')['display'], 'part')
        self.assertEqual(refused(bytes(damaged)), 4)

    def test_fallbacks(self):
        def why(data, end=0x8d200000):
            return L.place_gui(data, 0x8d110000, end, EXPORTS, 'sift')['why']
        no_part = L.without_gui(gui_file())
        self.assertEqual(why(no_part), 1)
        self.assertEqual(why(gui_file(guip_word=0x200)), 1)  # a newer GUIP major: skipped, not refused
        self.assertEqual(why(gui_file(artwork=None)), 2)  # no display record
        self.assertEqual(why(gui_file(display=dict(DISPLAY, paths=5))), 3)  # beyond the SDK's budget
        self.assertEqual(why(gui_file(state=False)), 4)
        self.assertEqual(why(gui_file(gui_part(align=16))), 13)
        self.assertEqual(why(gui_file(gui_part(entries=[0]))), 13)  # two entries at least
        self.assertEqual(why(gui_file(gui_part([(14, L.WORD, L.BASE_PART, 0, 0)]))), 14)
        self.assertEqual(why(gui_file(gui_part(imports=[len(L.EXPORT_NAMES)]))), 16)  # needs a newer export table
        data = gui_file()
        full = L.place_gui(data, 0x8d110000, 0x8d200000, EXPORTS, 'sift')['end'] - 0x8d110000
        self.assertEqual(why(data, 0x8d110000 + -(-full // 32) * 32 + len(data)), 0)
        self.assertEqual(why(data, 0x8d110000 + -(-full // 32) * 32 + len(data) - 4), 17)
        # Every fallback still registers the machine from its descriptor (no Refused); a
        # damaged section the GUI role reads is refused (SUMS) and shows its failure page.
        bad = bytearray(data)
        bad[L.gui_prefix(data).index(L.encode_idnt('Sift')) + 2] ^= 1
        with self.assertRaises(L.Refused) as refusal:
            L.place_gui(bytes(bad), 0x8d110000, 0x8d200000, EXPORTS, 'sift')
        self.assertEqual(refusal.exception.reason, 4)
        # A runtime that does not read GUIP (test 9's) skips it: the section is not critical.
        reads = L.READS
        try:
            L.READS = {t: m for t, m in reads.items() if t != b'GUIP'}
            self.assertEqual(L.place_gui(data, 0x8d110000, 0x8d200000, EXPORTS, 'sift')['why'], 1)
            self.assertEqual(refused(data), 0)
        finally:
            L.READS = reads
        # The old reader's DESC checks (1.1, a 32-byte head) still pass on a 1.2 descriptor.
        desc = dict((t, d) for t, d, _w in L.unpack(data)['sections'])[b'DESC']
        self.assertTrue(L.desc_valid(desc))
        self.assertEqual(L.DESC_HEAD.unpack_from(desc)[5], 64)


class Index(unittest.TestCase):
    def test_lines(self):
        text = (b'sift 255 84 on\r\n\n  karplus\t36  251 on  \nold 40 90 off\nsift 41 91 on\nBad 1 1 on\n'
                b'x 0 1 on\nx 1 256 on\nx 1 1 maybe\nx 1 1 on extra\nx 01 1 on\nlong_name_of_16c 1 1 on\nlast 7 8 on')
        enabled, problems = L.parse_index(text)
        self.assertEqual(enabled, [(1, 'sift', 255, 84, True), (3, 'karplus', 36, 251, True), (4, 'old', 40, 90, False),
                                   (11, 'x', 1, 1, True), (13, 'last', 7, 8, True)])
        self.assertEqual(problems, [(5, 'duplicate'), (6, 'malformed'), (7, 'malformed'), (8, 'malformed'),
                                    (9, 'malformed'), (10, 'malformed'), (12, 'malformed')])

    def test_slots_and_size(self):
        text = b''.join(b'm%d %d 90 %s\n' % (k, k + 1, b'off' if k % 2 else b'on') for k in range(L.SLOTS + 2))
        enabled, problems = L.parse_index(text)
        self.assertEqual(len(enabled), L.SLOTS)
        self.assertEqual(problems, [(L.SLOTS + 1, 'no free slot'), (L.SLOTS + 2, 'no free slot')])
        self.assertEqual(L.parse_index(b'a 1 1 on\n' * 1000), ([], [(0, 'too long')]))
        self.assertEqual(L.write_index([('sift', 255, 84, True), ('old', 40, 90, False)]), b'sift 255 84 on\nold 40 90 off\n')


class Glue(unittest.TestCase):
    def test_startup_without_loadable_is_unchanged(self):
        self.assertNotIn('sdk_loader', startup.render())
        self.assertNotIn('@', startup.render())
        self.assertEqual(startup.render(), startup.render(loadable=False))

    def test_both_roles_take_loaded_engines_from_the_runtime(self):
        # The base registers its built-in machines from their records; the runtime answers for its slots.
        text = startup.render(loadable=True)
        self.assertIn('        if (is_engine(record(i))) record(i).register_machine();\n    sdk_loader_event(1);\n}', text)
        self.assertIn('    sdk_machine_tables();\n    sdk_loader_event(3);\n', text)
        self.assertIn('    if (const int loaded = sdk_loader_catalog(name, id))\n        return loaded > 0 ? '
                      'stock_catalog_insert(catalog, name, id) : 0;\n    return stock_catalog_insert', text)
        self.assertIn('    if (sdk_loader_owned(page)) return 1;\n    return 0;', text)
        self.assertIn('    if (sdk_loader_installed(name)) return 1;\n    return 0;', text)
        self.assertIn('    sdk_machine_tables();\n    if (stock_gui_role()) sdk_loader_event(2);\n', text)
        self.assertIn('void sdk_project_locks_frame() { sdk_loader_frame();', text)
        self.assertIn('void sdk_project_locks_loaded(void* a0, u32 a1) { sdk_loader_project(a0);', text)

    def test_a_build_with_a_loaded_synth_generates_startup_with_the_hooks(self):
        from tooling import native
        with tempfile.TemporaryDirectory() as folder:
            for services, hooked in (({'loadable'}, True), (set(), False)):
                make = native.sdk_unit_source([], (), [], services, '0.0.0')
                text = Path(make(Path(folder), 'startup')[1]).read_text()
                self.assertEqual('sdk_loader_event(1);' in text, hooked)

    def test_naming_loadable_machines_keeps_the_collections_inputs(self):
        # The late-block counter (--profiling on) is one of them: losing it dropped its hooks from the image.
        from tooling import native
        machines = native.Collection([machine('fm2op', False), machine('sift', False)], (), {native.LATE_BLOCKS: True})
        self.assertEqual(native.collection_inputs(native.with_loadable(machines, [])), {native.LATE_BLOCKS: True})

    def test_default_build_has_no_loadable_part(self):
        from tooling import native
        machines = [machine('fm2op', False), machine('sift', False)]
        self.assertEqual(native.with_loadable(machines, []), machines)
        self.assertEqual(native.loadable_files(tempfile.gettempdir(), machines, {}, {}), {})
        self.assertFalse(any(L.is_body(m, 'voice') for m in machines))
        from tooling.adapters import generate_loaded_voice, generate_voice
        definition = {'id': 'sift', 'parameters': [{'label': 'A'}],
                      'resources': {'voiceBytes': 8, 'voiceAlignment': 4, 'voiceCapacity': 2, 'sharedBytes': 0,
                                    'outputPeakQ31': 1}}
        plain = SimpleNamespace(id='sift', prefix='sift', native_name='sift', kind='synth', loadable=False,
                                definition=definition)
        with tempfile.TemporaryDirectory() as folder:
            text = generate_voice(folder, plain).read_text()
            self.assertIn('static opxy::platform::pool::Pool<SdkVoices> sdk_pool;', text)
            self.assertIn('static Shared shared;', text)
            # A loaded synth's voice unit is its callback table only (interface 0.1): the base holds the pool.
            loaded = generate_loaded_voice(folder, SimpleNamespace(**{**vars(plain), 'loadable': 1})).read_text()
            self.assertIn('const void* const sift_audio[5] = {', loaded)
            for text in ('Pool<', 'Shared shared;', 'vtable'):
                self.assertNotIn(text, loaded)

    def test_stock_edits_for_loading(self):
        # Every machine loads at start (trappar/open-xy#23): the loadable service edits stock only
        # for the processors' agreement: the board receiver's default case, which takes its
        # message, and the audio role's background tick, which it shares with the audio transport
        # and the L2 loader, its handler running theirs too. Builds without a machine file are unchanged.
        from tooling import native
        from tooling.firmware import active_services, hook_symbol
        from tooling.pipeline import config
        profile = config()
        own = [p for p in profile['patches'] if p.get('service') == 'loadable']
        self.assertEqual([(p['address'], p['symbol'], p['call']) for p in own], [('0x8d5b18c4', 'sdk_loader_board', True)])
        tick = next(p for p in profile['patches'] if p['address'] == '0x8c0ba4f4')
        self.assertIn('loadable', profile['services']['audio_tick'])
        for services, symbol in (({'loadable'}, 'sdk_loader_tick_hook'), ({'loadable', 'l2_loader'}, 'sdk_loader_tick_hook'),
                                 ({'l2_loader', 'telemetry'}, 'sdk_l2_tick_hook'), ({'telemetry'}, 'sdk_telemetry_tick')):
            self.assertEqual(hook_symbol(tick, services), symbol)
        fallbacks = native.service_fallbacks({'loadable'})
        self.assertEqual(fallbacks['telemetry']['sdk_telemetry_tick'], 'kit_absent')
        self.assertEqual(fallbacks['l2_loader']['sdk_l2_tick'], 'kit_absent')
        plain = [machine('fm2op', False), machine('sift', False)]
        loaded = [machine('fm2op', False), machine('sift')]
        self.assertNotIn('loadable', active_services(profile, native.service_users(plain)))
        self.assertIn('loadable', active_services(profile, native.service_users(loaded)))

    def test_call_out_of_reach_goes_through_a_veneer(self):
        # A part the heap puts more than 16 MiB from an export reaches it through a veneer
        # after its blocks (P2.H, P2.L, JUMP (P2)); a call it reaches stays direct.
        part = synthetic_part()
        far = 0x8b000000
        near = L.place(synthetic_file(part), 0x8d110000, 0x8d200000, EXPORTS, 'sift')
        self.assertEqual(near['veneers'], b'')
        placed = L.place(synthetic_file(part), far, far + 0x100000, EXPORTS, 'sift')
        target = EXPORTS[part['imports'][0]]
        veneer = -(-placed['end'] // 4) * 4
        self.assertEqual(placed['veneers'], struct.pack('<5H', 0xe14a, target >> 16, 0xe10a, target & 0xffff, 0x0052))
        self.assertEqual(L.call_target(placed['image'], 12, placed['at']), veneer)
        self.assertEqual(L.call_target(placed['image'], 16, placed['at']), placed['at'] + 20)

    def test_generated_runtime(self):
        machines = [machine('qqbuilt', False), machine('qqsift'), machine('qqother')]
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, machines, '/yaffs2/x').read_text()
        self.assertIn('const char kIndex[] = "/yaffs2/x/open-xy/machines/machines.txt";', text)
        self.assertIn(f'const u32 kAbiMajor = {L.ABI_MAJOR}, kAbiMinor = {L.ABI_MINOR}, kStockOs = 0x00010201;', text)
        self.assertIn('void sdk_export_4() __asm__("_memset");', text)
        self.assertIn('const u32 kRows = 2 + kSlots;', text)  # one built-in machine's rows, plus a terminator
        self.assertIn('const char kAsset[] = "xymod.svg";', text)
        # The GUI role reads GUIP (all majors 1) and logs why a slot got the generic page.
        self.assertIn('const char* const kTags[] = {"IDNT", "DESC", "REQS", "AUDP", "NEED", "GUIP", "SUMS", "L2PL"};', text)
        self.assertIn('const char* const kDisplayReasons[32] = {"ok", "no-part", "no-display", "budget", "no-state", ', text)
        self.assertEqual({t: v for t, v in L.READS.items()}, dict.fromkeys(L.READS, 1))
        for name in ('qqbuilt', 'qqsift', 'qqother'):  # nothing per machine, on either role
            self.assertNotIn(name, text)
        with self.assertRaises(ValueError):
            L.generate(tempfile.gettempdir(), machines, 'loaded')

    def test_a_slot_may_hold_every_block_it_takes(self):
        # A preloading GUI role takes the audio role's blocks (part, voice pool, L2 blob) and its
        # own (descriptor, GUI part, renderer): with room for five, every renderer was refused
        # (display=generic reason=no-room) once the voice pool took a block of its own.
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
        taken = int(text.split('const u32 kTaken = ')[1].split(';')[0])
        sites = text.count('take(s, ')
        self.assertEqual(text.count('place_part(section['), 2)  # AUDP and GUIP, one block each
        self.assertGreaterEqual(taken, sites + 1)

    def test_preset_check_answers_from_the_index(self):
        # Device test 8: stock's preset scan asks before the GUI role registers anything,
        # so an answer that waited for registration hid every loaded machine's presets.
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
        body = text[text.index('int sdk_loader_installed(const void* name) {'):]
        body = body[:body.index('\n}\n')]
        self.assertNotIn('registered) >= 1 &&', body)
        self.assertIn('read_index();', body)
        self.assertIn('r.name = slots[k].id;', body)
        self.assertIn('bool read_index() {\n    if (!index_read) {', text)  # once per role, whoever asks first
        self.assertIn('note_catalog(k, id, admitted);', text)
        self.assertIn('note_first_frame();', text)

    def test_activated_only_where_both_roles_agree(self):
        # Contract section 6: each role prepares, the GUI role sends its results, the audio role
        # activates only what both prepared alike, frees the rest and answers, and the GUI role
        # follows the answer. Until then a slot's factory is the silent one and its page generic.
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
            forced = L.generate(folder, [machine('sift')], '/yaffs2', disagree='sift').read_text()
        body = lambda head: text[text.index(head):][:text[text.index(head):].index('\n}\n')]
        self.assertIn('const char kForceDisagree[] = "";', text)
        self.assertIn('const char kForceDisagree[] = "sift";', forced)
        register = body('void register_slot(u32 k) {')
        self.assertNotIn('s.active =', register)  # prepared, not activated
        self.assertIn('prepared = true;', body('void load_all() {'))
        gui_load = body('void gui_load_all() {')
        self.assertLess(gui_load.index('gui_slot(k);'), gui_load.index('send_results();'))
        self.assertIn('v.record = nullptr;', body('void gui_slot(u32 k) {'))  # the generic page until agreed
        # Agreed: both prepared it (reason 0) with the same engine, page and file CRC.
        verdict = body('u32 verdict(u32 k, u32 count) {')
        self.assertIn('!g[0] && g[1] == (s.engine & 255) && g[2] == (s.page & 255) && get32(g + 3) == s.crc', verdict)
        decide = body('void decide(bool timed_out) {')
        self.assertIn('s.active = s.machine;', decide)
        self.assertIn('give_back(s);  // logs each block (emit): before this slot\'s line\n            s.reason = v;', decide)
        # The audio role decides in bg_worker, never in the receiver or the audio task.
        tick = body('void sdk_loader_tick() {')
        self.assertIn('void (*job)(void*) = &agree_job;', tick)
        self.assertIn('(0x8d4dd728)(nullptr, 0, job, 0);', tick)
        self.assertIn('kAudioWait', tick)
        receiver = body('u32 sdk_loader_board(void* board, const unsigned char* message) {')
        self.assertIn('stock<u32(void*, const unsigned char*)>(0x8d5aeb58)(board, message)', receiver)
        self.assertNotIn('give_back', receiver)
        self.assertIn('kAudioWait = 15 * 3049, kGuiWait = 20 * 3049', text)  # the GUI waits longer
        follow = body('void follow_audio() {')
        self.assertIn('if (kept[k]) show_part(k);', follow)
        self.assertLess(follow.index('descs[k] = nullptr;'), follow.index('give_back(s);'))
        show = body('void show_part(u32 k) {')
        # Built with ID 0 (stock asserts on an occupied page slot), then given its page back.
        self.assertIn('base_construct(&o->base, 0, asset_of(k));', show)
        self.assertIn('o->base.page = slots[k].page;', show)
        frame = body('void sdk_loader_frame() {')
        self.assertLess(frame.index('status();'), frame.index('follow_audio();'))
        self.assertEqual(L.MESSAGES[23], 'processors disagree')
        self.assertEqual(L.REASONS[17], 'no room')

    def test_failure_messages(self):
        self.assertEqual(set(L.MESSAGES), set(L.REASONS))
        self.assertEqual(L.failure_message('sift', 1), 'sift: not installed')
        self.assertEqual(L.failure_message('choir', 17), 'choir: does not fit in memory')
        self.assertEqual(L.failure_message('broken', 4), 'broken: damaged file')
        self.assertTrue(all(len(f'{"x" * 15}: {m}') <= 39 for m in L.MESSAGES.values()))  # the page's line
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
        table = text[text.index('kMessages[32] = {') + 17:].split('};')[0]
        self.assertEqual([t.strip().strip('"') for t in table.split(',')],
                         [L.MESSAGES.get(r, 'did not load') for r in range(32)])

    def test_generic_page_layout(self):
        import re
        import xml.etree.ElementTree as ET
        svg = L.generic_page().decode('utf-8')
        root = ET.fromstring(svg)
        texts = {e.get('id'): e for e in root.iter('{http://www.w3.org/2000/svg}text') if e.get('id')}
        self.assertEqual(tuple(t for t in texts if t.startswith('xymod_')), L.PAGE_TEXTS)
        groups = {e.get('id') for e in root.iter('{http://www.w3.org/2000/svg}g')}
        self.assertLessEqual({'values', 'titles'}, groups)  # stock's four controls, as every synth page
        for id, x, y, size in L.page_layout():
            self.assertTrue(0 <= x < 480 and 20 + size <= y <= 220, id)
        self.assertIsNone(re.search(r'\d\.\d{5}', svg))  # stock's parser halts on five decimals

    def test_descriptor_round_trip(self):
        from tooling.adapters import control_cycles
        parameters = [{'label': f'P{i}', 'mapping': {'kind': 'linear'}} for i in range(4)]
        parameters += [{'label': 'Mode', 'control': 1, 'mapping': {'kind': 'enum', 'labels': ['Saw', 'Square', 'Noise']}},
                       {'label': 'Gap', 'absent': True, 'mapping': {'kind': 'linear'}}]
        definition = {'parameters': parameters, 'press': 'page', 'resources': {'outputPeakQ31': 7, 'stereoOutput': True}}
        d = L.decode_desc(L.encode_desc(definition, 1))
        self.assertEqual((d['record_flag'], d['peak'], d['flags'], d['hide_pages']), (1, 7, 1 | 4 | 8, 0))
        following = control_cycles(definition)
        self.assertEqual([p['next'] for p in d['parameters']], following[:6])
        self.assertEqual([p['label'] for p in d['parameters']], ['p0', 'p1', 'p2', 'p3', 'mode', 'gap'])
        self.assertEqual([p['lfo'] for p in d['parameters']], [0, 1, 2, 3, 1, 1])
        self.assertEqual([p['steps'] for p in d['parameters']], [0, 0, 0, 0, 3, 0])
        self.assertEqual([p['flags'] for p in d['parameters']], [1, 1, 1, 1, L.ENUM, L.ABSENT])
        self.assertEqual(d['parameters'][4]['choices'], ['Saw', 'Square', 'Noise'])
        self.assertTrue(L.desc_valid(L.encode_desc(definition, voice=VOICE)))
        self.assertEqual(L.decode_desc(L.encode_desc(definition, voice=VOICE))['voice'], VOICE)
        # Interface 0.1: the base holds the voices, so a descriptor without a usable voice record is refused.
        self.assertFalse(L.desc_valid(L.encode_desc(definition)))
        for bad_voice in ((18, 4, 16, 2, 0, 4), (16, 3, 16, 2, 0, 4), (16, 4, 20, 2, 0, 4), (16, 4, 16, 0, 0, 4),
                          (16, 4, 16, 2, 0, 8192)):
            self.assertFalse(L.desc_valid(L.encode_desc(definition, voice=bad_voice)), bad_voice)
        bad = bytearray(L.encode_desc(definition, voice=VOICE))
        struct.pack_into('<H', bad, L.DESC_HEAD.size + L.DESC_TAIL.size + L.DESC_MORE.size + 4 * L.PARAMETER.size + 22,
                         0)  # an enum with no choices
        self.assertFalse(L.desc_valid(bytes(bad)))

    def test_track_control_and_shift_row_records(self):
        control = {'stateBytes': 4, 'stateAlignment': 4, 'unique': True, 'aux': [12], 'savedBytes': 572, 'sharedLfo': True}
        definition = {'parameters': [{'label': 'Rate', 'default': 0.5, 'mapping': {'kind': 'linear'}}],
                      'resources': {'outputPeakQ31': 5, 'voiceBytes': 4, 'trackControl': control},
                      'shift': [{'id': 'oct', 'label': 'Octave', 'default': 0.375,
                                 'mapping': {'kind': 'enum', 'labels': ['16ft', '8ft', '4ft', '2ft']}}]}
        desc = L.decode_desc(L.encode_desc(definition))
        saved, aux, flags, *defaults, state_bytes, state_align = desc['control']
        self.assertEqual((saved, aux, flags), (572, 1 << 11, L.CONTROL_UNIQUE | L.CONTROL_SHARED_LFO))
        self.assertEqual(defaults, [16384 << 16] + [0] * 7)
        self.assertEqual((state_bytes, state_align), (4, 4))
        count, *rest = desc['shift']
        self.assertEqual((count, rest[:8]), (1, [4, 1, 1, 1, 1, 1, 1, 1]))
        self.assertEqual(rest[16][:16].rstrip(b'\0'), b'octave')
        plain = L.decode_desc(L.encode_desc(machine().definition))
        self.assertEqual((plain['control'], plain['shift']), (None, None))

    def test_service_needs_and_exports(self):
        conductor = machine(resources={'outputPeakQ31': 5, 'voiceBytes': 4,
                                       'trackControl': {'stateBytes': 4, 'stateAlignment': 4, 'unique': True, 'aux': [12]}})
        self.assertIn('service.control', L.needs(conductor, dict(requests=[])))
        self.assertEqual(L.gui_entries(conductor)[2:], ['sift_control_reset', 'sift_control'])
        # The base holds the control states: one for a unique machine, else one per track, each rounded to its alignment.
        conductor.definition['resources']['display'] = DISPLAY
        self.assertEqual(L.gui_requests(conductor)[1:], [(L.CONTROL_STATE, 4, 4)])
        shared = machine(resources={'outputPeakQ31': 5, 'voiceBytes': 4, 'display': DISPLAY,
                                    'trackControl': {'stateBytes': 6, 'stateAlignment': 4, 'aux': [12]}})
        self.assertEqual(L.gui_requests(shared)[1:], [(L.CONTROL_STATE, 16 * 8, 4)])
        bare = L.export_symbols(())
        self.assertEqual(bare[L.EXPORT_NAMES.index('_sdk_control_display')], 'kit_absent')
        self.assertEqual(L.export_symbols({'control'})[L.EXPORT_NAMES.index('_sdk_control_display')], '_sdk_control_display')

    def test_qualification(self):
        self.assertIsNone(L.disqualified(machine(resources={'sharedBytes': 131332})))
        self.assertIsNone(L.disqualified(machine(resources={'trackControl': True})))  # the GUI part runs it
        self.assertIsNotNone(L.disqualified(machine(resources={'trackStage': True})))


BODY = r"""
    .text
    .global _body_factory
_body_factory:
    CALL ___udivsi3;
    JUMP.L ___udivsi3;
    CALL _body_name;
    P0.L = _table;
    P0.H = _table;
    P1.L = _voices + 8;
    P1.H = _voices + 8;
    RTS;
    .global _body_name
_body_name:
    RTS;
    .data
    .align 4
_table:
    .long _body_name
    .long _memset
    .long _state + 4
    .long _voices + 36
    .bss
    .align 4
_state:
    .space 64
    .section .bss.~oxl_voices,"aw",@nobits
    .align 8
_voices:
    .space 40
"""
GUI = r"""
    .text
    .global _gui_reset
_gui_reset:
    CALL ___udivsi3;
    RTS;
    .global _gui_render
_gui_render:
    CALL _gui_reset;
    P0.L = _shapes;
    P0.H = _shapes;
    RTS;
    .global _gui_valid
_gui_valid:
    JUMP.L _memset;
    .data
    .align 4
_shapes:
    .long _gui_valid
    .long _memset
    .long _scratch + 8
    .bss
    .align 4
_scratch:
    .space 24
"""
FIRMWARE = r"""
    .text
    .global ___udivsi3
___udivsi3:
    RTS;
    .global _memset
_memset:
    RTS;
"""


def blackfin_tools():
    home = Path(os.environ.get('OPXY_TEST_COMPILER') or Path(__file__).parents[1] / 'local/toolchain') / 'bin'
    tools = {name: home / f'bfin-elf-{name}' for name in ('as', 'ld')}
    return tools if all(p.is_file() for p in tools.values()) else None


# The real machines' room (loader-test-11's log: `used=`), for the residency simulation.
FOOTPRINTS = {'karplus': 80984, 'sift': 20561, 'acidline': 30604, 'macroosc': 242624, 'choir': 408317, 'bitflip': 120397,
              'atlas': 65805, 'crease': 307657, 'mando': 213857, 'tandem': 37573, 'vader': 186241}


if __name__ == '__main__':
    unittest.main()


from test_sample_services import HOST_CXX  # noqa: E402


@unittest.skipUnless(HOST_CXX, 'No working host C++ compiler (set OPXY_TEST_HOST_CXX)')
class RuntimeMultiplyTests(unittest.TestCase):
    def test_the_runtime_multiply_is_the_low_64_bits_of_the_product(self):
        # The export ___muldi3 is the runtime's own (sdk_muldi3), so the base needs no compiler archive.
        template = (loadable.ROOT / "sdk/platform/opxy-1.2.1" / loadable.TEMPLATE).read_text(encoding='utf-8')
        body = template.split('// BEGIN sdk_muldi3\n')[1].split('// END sdk_muldi3')[0]
        values = [0, 1, 2, 0xffff, 0x10000, 0xffffffff, 0x100000000, 0x123456789abcdef0, 0xfedcba9876543210,
                  0x7fffffffffffffff, 0x8000000000000000, 0xffffffffffffffff, 0x00000000deadbeef, 0xcafef00d00000000]
        cases = [(a, b) for a in values for b in values]
        main = ('#include <cstdio>\ntypedef unsigned int u32;\n' + body + 'int main() {\n' +
                ''.join(f'    std::printf("%llu\\n", sdk_muldi3({a}ull, {b}ull));\n' for a, b in cases) + '}\n')
        with tempfile.TemporaryDirectory() as temp:
            source, program = Path(temp) / 'm.cpp', Path(temp) / 'm'
            source.write_text(main, encoding='utf-8')
            subprocess.run([HOST_CXX, '-O1', '-o', str(program), str(source)], check=True, capture_output=True)
            out = subprocess.run([str(program)], check=True, capture_output=True, text=True).stdout.split()
        self.assertEqual([int(x) for x in out], [a * b % 2 ** 64 for a, b in cases])

    def test_the_export_table_binds_the_runtime_multiply(self):
        self.assertEqual(loadable.EXPORT_SYMBOLS[loadable.EXPORT_NAMES.index('___muldi3')], 'sdk_muldi3')
        self.assertTrue(all(symbol == name for name, symbol in zip(loadable.EXPORT_NAMES, loadable.EXPORT_SYMBOLS)
                            if name != '___muldi3'))
