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
    sections = [(b'IDNT', L.encode_idnt('Sift', 'someone', 'MIT')), (b'DESC', L.encode_desc(machine().definition)),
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
    sections = [(b'IDNT', L.encode_idnt('Sift')), (b'DESC', L.encode_desc(definition, artwork=artwork)),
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
            8: synthetic_file(device=b'OPZZ'), 9: synthetic_file(stock_os=0x00010205), 10: synthetic_file(kind=4),
            11: synthetic_file(id='karplus'), 12: synthetic_file(drop=(b'REQS',)),
            13: synthetic_file(synthetic_part() | dict(align=16)),
            14: synthetic_file(synthetic_part([(22, L.WORD, L.BASE_PART, 0, 0)])),
            15: synthetic_file(synthetic_part([(12, L.CALL, L.BASE_ABSOLUTE, 0, 0x8f000000)])),
            16: synthetic_file(synthetic_part(imports=[len(L.EXPORT_NAMES)])),
            20: synthetic_file(extra=[(b'XTRA', b'', L.CRITICAL | 0x100)]),
            21: synthetic_file(need=('memory.shared', 'ui.shift-row')),
        }
        for reason, data in cases.items():
            self.assertEqual(refused(data), reason, L.REASONS[reason])
        # The audio role streams the file: only the part and its blocks (0xa0 bytes) take room.
        self.assertEqual(refused(good, end=0x8d110000 + 0xa0), 0)
        self.assertEqual(refused(good, end=0x8d110000 + 0x9f), 17)  # the area is full
        self.assertEqual(L.part_plan(L.encode_part(synthetic_part()), [(L.VOICES, 40, 8), (L.SHARED, 64, 64)]), (64, 0x80 + 64))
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


class GuiPart(unittest.TestCase):
    def test_round_trip(self):
        data = gui_file()
        fields = L.unpack(data)
        self.assertEqual(fields['flags'], L.HAS_GUI_PART)
        sections = {t: (d, w) for t, d, w in fields['sections']}
        self.assertEqual(sections[b'GUIP'], (L.encode_part(gui_part()), 0x100))  # 1.0, not critical
        self.assertEqual(sections[b'DESC'][1], L.CRITICAL | 0x102)  # DESC 1.2: the display record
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
        order = [t for t, *_ in L.unpack(L.pack_machine(m, synthetic_part(), gui_part()))['sections']]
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
        self.assertEqual(why(gui_file(gui_part(entries=[0, 4]))), 13)  # three entries at least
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
        self.assertEqual(L.DESC_HEAD.unpack_from(desc)[5], 40)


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

    def test_effect_lines(self):
        # Feasibility (trappar/open-xy#36): a fifth token `effect` marks a send effect's number.
        enabled, problems = L.parse_index(b'ringmod 1 21 on effect\nx 2 21 on effects\nsift 255 84 on\n')
        self.assertEqual(enabled, [(1, 'ringmod', 1, 21, True, 'effect'), (3, 'sift', 255, 84, True)])
        self.assertEqual(problems, [(2, 'malformed')])
        self.assertEqual(L.write_index([('ringmod', 1, 21, True, 'effect'), ('sift', 255, 84, True)]),
                         b'ringmod 1 21 on effect\nsift 255 84 on\n')

    def test_player_lines(self):
        # Feasibility (trappar/open-xy#36): a fifth token `player` marks a note player's stock type.
        enabled, problems = L.parse_index(b'chords 20 172 on player\nx 21 172 on players\n')
        self.assertEqual(enabled, [(1, 'chords', 20, 172, True, 'player')])
        self.assertEqual(problems, [(2, 'malformed')])
        self.assertEqual(L.write_index([('chords', 20, 172, True, 'player')]), b'chords 20 172 on player\n')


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

    def test_default_build_has_no_loadable_part(self):
        from tooling import native
        machines = [machine('fm2op', False), machine('sift', False)]
        self.assertEqual(native.with_loadable(machines, []), machines)
        self.assertEqual(native.loadable_files(tempfile.gettempdir(), machines, {}, {}), {})
        self.assertFalse(any(L.is_body(m, 'voice') for m in machines))
        from tooling.adapters import generate_voice
        definition = {'id': 'sift', 'parameters': [{'label': 'A'}],
                      'resources': {'voiceBytes': 8, 'voiceAlignment': 4, 'voiceCapacity': 2, 'sharedBytes': 0,
                                    'outputPeakQ31': 1}}
        plain = SimpleNamespace(id='sift', prefix='sift', native_name='sift', kind='synth', loadable=False,
                                definition=definition)
        with tempfile.TemporaryDirectory() as folder:
            text = generate_voice(folder, plain).read_text()
            self.assertIn('static Slot voices[kVoices];\nstatic Shared shared;', text)
            loaded = generate_voice(folder, SimpleNamespace(**{**vars(plain), 'loadable': 1})).read_text()
            self.assertIn('voices[kVoices] __attribute__((section(".bss.~oxl_voices")));', loaded)

    def test_engine_hooks_only_in_loadable_builds(self):
        # https://github.com/trappar/xy-forever/issues/69: A's two calls of stock's track-engine setter 8d50e740 go to the runtime's hook;
        # each site's reviewed bytes are that call (assemble refuses a stock image that differs).
        from tooling import native
        from tooling.firmware import active_services, decode_branch, patch_active
        from tooling.pipeline import config
        profile = config()
        sites = {int(p['address'], 16): p for p in profile['patches'] if p.get('service') == 'loadable'}
        # The WAV reader's file calls (feasibility, trappar/open-xy#36): a sample engine's samples served from its file.
        from tooling.firmware import absolute_target
        reader = {0x8d4fda5c: ('sdk_loader_sample_open', 0x8fed0348),
                  **{a: ('sdk_loader_sample_read', 0x8fed05bc) for a in (0x8d4fd7a0, 0x8d4fd7e2, 0x8d4fd80a)},
                  0x8d4fd85a: ('sdk_loader_sample_seek', 0x8fed06cc),
                  **{a: ('sdk_loader_sample_close', 0x8fed00ae) for a in (0x8d4fd898, 0x8d4fd940, 0x8d4fdac4)}}
        for site, (symbol, target) in reader.items():
            patch = sites.pop(site)
            self.assertEqual((patch['kind'], patch['symbol'], patch['call'], patch['length']), ('hook', symbol, True, 8))
            self.assertEqual(absolute_target(bytes.fromhex(patch['before'])), target)
        self.assertEqual(sorted(sites), [0x8d4e0a2c, 0x8d57c87a, 0x8d5b1324])
        # The effect list's insert (feasibility, trappar/open-xy#36): stock's 8d5bd928 through the runtime.
        fx = sites.pop(0x8d4e0a2c)
        self.assertEqual((fx['kind'], fx['symbol'], fx['call'], fx['length']), ('hook', 'sdk_loader_fx_list', True, 4))
        self.assertEqual(decode_branch(0x8d4e0a2c, bytes.fromhex(fx['before'])), (0x8d5bd928, True))
        for site, patch in sites.items():
            self.assertEqual((patch['kind'], patch['symbol'], patch['call'], patch['length']),
                             ('hook', 'sdk_loader_engine', True, 4))
            self.assertEqual(decode_branch(site, bytes.fromhex(patch['before'])), (0x8d50e740, True))
        plain = [machine('fm2op', False), machine('sift', False)]
        loaded = [machine('fm2op', False), machine('sift')]
        self.assertNotIn('loadable', active_services(profile, native.service_users(plain)))
        self.assertIn('loadable', active_services(profile, native.service_users(loaded)))
        self.assertFalse(any(patch_active(p, active_services(profile, native.service_users(plain)))
                             for p in sites.values()))
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
        self.assertIn('void sdk_loader_engine(void* object, u32 track, u32 number, u32 extra, u32 more) {', text)
        self.assertIn('const u32 kSites[2] = {0x8d5b1328, 0x8d57c87e};', text)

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
        self.assertIn('const char* const kTags[] = {"IDNT", "DESC", "REQS", "AUDP", "NEED", "GUIP", "SUMS"};', text)
        self.assertIn('const char* const kDisplayReasons[32] = {"ok", "no-part", "no-display", "budget", "no-state", ', text)
        self.assertEqual({t: v for t, v in L.READS.items()}, dict.fromkeys(L.READS, 1))
        for name in ('qqbuilt', 'qqsift', 'qqother'):  # nothing per machine, on either role
            self.assertNotIn(name, text)
        with self.assertRaises(ValueError):
            L.generate(tempfile.gettempdir(), machines, 'loaded')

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

    def test_audio_failure_shows_the_failure_page(self):
        # Device test 11: the audio role refused vader (17) while the GUI role placed its part
        # and drew vader's own page, empty. The GUI role never calls a part whose audio side is
        # absent: at registration when the audio word is already there, else once it arrives.
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2').read_text()
        body = lambda head: text[text.index(head):][:text[text.index(head):].index('\n}\n')]
        load_all = body('void gui_load_all() {')
        self.assertLess(load_all.index('catch_audio();'), load_all.index('gui_slot(k);'))
        gui_slot = body('void gui_slot(u32 k) {')
        self.assertIn('const u32 audio = audio_reason(k);', gui_slot)
        self.assertIn('v.record = audio ? nullptr : o.record;', gui_slot)  # no part page, so the generic one
        self.assertIn('kept[k] = o.record;', gui_slot)  # its page again once the failure clears (follow_audio)
        self.assertIn('kDisplayReasons[(reason || audio ? 18 : o.display) & 31]', gui_slot)
        self.assertEqual(L.DISPLAY_REASONS[18], 'failed')
        switch = body('void follow_audio() {')
        self.assertIn('displays[k].record = audio ? nullptr : kept[k];', switch)  # the part is never called meanwhile
        self.assertIn('screens[k].vtable = static_cast<const char*>(vtable_of(k));', switch)
        self.assertIn('screens[k].asset = asset_of(k);', switch)
        # Built with ID 0 (stock asserts on an occupied page slot), then given its page back.
        self.assertIn('base_construct(&o->base, 0, asset_of(k));', switch)
        self.assertIn('o->base.page = slots[k].page;', switch)
        self.assertIn('audio ? GenericPage::init(o) : PartPage::init(o);', switch)
        frame = body('void sdk_loader_frame() {')
        self.assertLess(frame.index('status();'), frame.index('follow_audio();'))
        part = body('struct PartPage {')
        self.assertNotIn('"failed"', part)
        # A machine turned off is unchanged: the GUI role's own reason, never read.
        self.assertIn('u32 reason_of(u32 k) { return slots[k].reason ? slots[k].reason : audio_reason(k); }', text)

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
        self.assertTrue(L.desc_valid(L.encode_desc(definition)))
        bad = bytearray(L.encode_desc(definition))
        struct.pack_into('<H', bad, L.DESC_HEAD.size + L.DESC_TAIL.size + 4 * L.PARAMETER.size + 22, 0)  # an enum with no choices
        self.assertFalse(L.desc_valid(bytes(bad)))

    def test_qualification(self):
        self.assertIsNone(L.disqualified(machine(resources={'sharedBytes': 131332})))
        self.assertIsNotNone(L.disqualified(machine(resources={'trackControl': True})))

    def test_not_built_with_the_on_chip_loader_or_hot_code(self):
        # Both use the module reservation's free tail, which is the loadable area (trappar/open-xy#23).
        from dataclasses import replace
        from tooling import native
        from tooling.extensions import extension_at
        from tooling.pipeline import config
        from machine_fixtures import fixture
        synth = replace(fixture('probesynth'), loadable=1)
        cpu = native.Collection([synth], [extension_at(Path(__file__).resolve().parents[1] / 'extensions/cpu')])
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'l2_loader or hot_code capability'):
                native.compile_collection(folder, None, None, config(), cpu, {}, '0.0.0')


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


class OnDemand(unittest.TestCase):
    """https://github.com/trappar/xy-forever/issues/69: the audio role loads a machine when a track names it and releases unused ones,
    least recently used first (tooling/loadable.py Arena and Residency, loadable.cpp.in)."""

    def test_arena_first_fit_and_merging(self):
        a = L.Arena(0x1000, 0x1400, capacity=3)
        self.assertEqual([a.reserve(0x100, 32, k) for k in 'abc'], [0x1000, 0x1100, 0x1200])
        self.assertIsNone(a.reserve(0x20, 32, 'd'))  # every block taken
        a.release(0x1100)
        self.assertEqual(a.free(), (0x200, 0x100))
        self.assertIsNone(a.reserve(0x101, 32, 'd'))
        self.assertEqual(a.reserve(0x80, 64, 'd'), 0x1100)
        a.release(0x1000)
        a.release(0x1100)
        self.assertEqual(a.free(), (0x300, 0x200))  # the freed neighbours are one gap
        self.assertEqual(a.reserve(0x200, 0x200, 'e'), 0x1000)
        self.assertEqual(a.reserve(0x10, 0x400, 'f'), None)  # 0x1400 is the end

    def test_a_period_places_each_part_at_its_own_offset_whatever_came_before(self):
        # --loadable-period: the offset comes from the ID alone, on a line and the alignment.
        offset = L.placement_offset('bloom', 32, 16384)
        self.assertEqual(offset, L.placement_offset('bloom', 32, 16384))
        self.assertTrue(0 <= offset < 16384 and offset % 32 == 0)
        self.assertEqual(L.placement_offset('bloom', 32, 0), 0)
        self.assertEqual(L.placement_offset('bloom', 4096, 16384) % 4096, 0)
        self.assertNotEqual(L.placement_offset('bloom', 32, 16384), L.placement_offset('fm2op', 32, 16384))
        plans = [('bloom', 0x6000, 32), ('fm2op', 0x3000, 32)]
        starts = {}
        for order in (plans, plans[::-1]):
            r = L.Residency(L.Arena(0x8d31fba0, 0x8d500000, period=16384), order)
            for _kind, k, at in r.job([0, 1, None, None, None, None, None, None], 1):
                starts.setdefault(order[k][0], set()).add(at % 16384)
                self.assertEqual(at % 16384, L.placement_offset(order[k][0], 32, 16384))
        self.assertEqual({id: len(s) for id, s in starts.items()}, {'bloom': 1, 'fm2op': 1})
        for bad in (2048, 12288, 1 << 17, -1):
            with self.assertRaises(ValueError), tempfile.TemporaryDirectory() as folder:
                L.generate(folder, [machine('sift')], '/yaffs2', period=bad)
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2', period=16384).read_text()
        self.assertIn('const u32 kPeriod = 16384;', text)
        # The runtime's offset is the same FNV-1a over the ID, and both of a load's trials use it.
        self.assertIn('h = (h ^ static_cast<u8>(id[i])) * 0x01000193u;', text)
        self.assertIn('return (h % kPeriodLines * kLine) & ~(align - 1);', text)
        self.assertIn('const int n = victims(named, s.plan.bytes, s.plan.align, offset, order);', text)
        self.assertIn('start = reserve(sdram, s.plan.bytes, s.plan.align, k, offset);', text)

    def test_least_recently_used_unused_machine_goes_first(self):
        plans = [('a', 0x100, 32), ('b', 0x100, 32), ('c', 0x100, 32), ('d', 0x100, 32)]
        r = L.Residency(L.Arena(0, 0x300), plans)
        self.assertEqual(r.job([0, 1, 2, None, None, None, None, None], 1), [('load', 0, 0), ('load', 1, 0x100), ('load', 2, 0x200)])
        r.render(0, 5)  # a's last note, after its track changed away below
        self.assertEqual(r.job([None, None, 2, None, None, None, None, None], 4), [])  # nothing needs room: all stay
        r.render(0, 5)
        # d needs room: b (last used at 4) goes before a (rendered at 5); c is in use.
        self.assertEqual(r.job([None, None, 2, 3, None, None, None, None], 6), [('release', 1), ('load', 3, 0x100)])
        self.assertEqual(r.job([1, None, 2, 3, None, None, None, None], 7), [('release', 0), ('load', 1, 0)])

    def test_in_use_never_released_and_does_not_fit(self):
        plans = [('a', 0x200, 32), ('b', 0x200, 32), ('c', 0x100, 32)]
        r = L.Residency(L.Arena(0, 0x400), plans)
        self.assertEqual(r.job([0, 2, None, None, None, None, None, None], 1), [('load', 0, 0), ('load', 2, 0x200)])
        # b needs 0x200: only c's 0x100 at the end is free, a and c are in use: 17, nothing released.
        self.assertEqual(r.job([0, 2, 1, None, None, None, None, None], 2), [('failed', 1, 17)])
        self.assertEqual(r.at, {0: 0, 2: 0x200})
        # c's track changes away: c goes, and b, which failed with 17, loads at the next job.
        self.assertEqual(r.job([0, None, 1, None, None, None, None, None], 3), [('release', 2), ('load', 1, 0x200)])
        self.assertEqual(r.reason[1], 0)
        # A machine bigger than the whole arena fails without releasing anything.
        r = L.Residency(L.Arena(0, 0x400), plans + [('huge', 0x401, 32)])
        r.job([0, None, None, None, None, None, None, None], 1)
        self.assertEqual(r.job([None, 3, None, None, None, None, None, None], 2), [('failed', 3, 17)])
        self.assertEqual(r.at, {0: 0})

    def test_a_bad_file_is_not_retried(self):
        r = L.Residency(L.Arena(0, 0x400), [('a', 0x100, 32), ('b', 0x100, 32)], refuse={1: 4})
        self.assertEqual(r.job([0, 1, None, None, None, None, None, None], 1), [('load', 0, 0), ('failed', 1, 4)])
        self.assertEqual(r.arena.free(), (0x300, 0x300))  # its room given back
        self.assertEqual(r.job([1, 0, None, None, None, None, None, None], 2), [])

    def test_device_scenario(self):
        # The device test's image: the 11 machines, the arena capped at 768 KiB. Its project has
        # choir, vader and crease on tracks 1-3 (engine table entries 0-2), the rest built in.
        ids = list(FOOTPRINTS)
        plans = [(id, FOOTPRINTS[id], 32) for id in ids]
        k = {id: ids.index(id) for id in ids}
        r = L.Residency(L.Arena(0, 786432), plans)
        tracks = lambda *names: [k.get(n) for n in names] + [None] * (8 - len(names))
        boot = r.job(tracks('choir', 'vader', 'crease'), 1)
        self.assertEqual(boot, [('load', k['choir'], 0), ('load', k['vader'], 408320), ('failed', k['crease'], 17)])
        # Step 2: track 1 to sift: sift fits beside them; crease then needs choir's room.
        step2 = r.job(tracks('sift', 'vader', 'crease'), 2)
        self.assertEqual(step2, [('load', k['sift'], 594592), ('release', k['choir']), ('load', k['crease'], 0)])
        # Step 3: track 1 back to choir: releasing sift is not enough, so nothing is released.
        step3 = r.job(tracks('choir', 'vader', 'crease'), 3)
        self.assertEqual(step3, [('failed', k['choir'], 17)])
        self.assertEqual(set(r.at), {k['vader'], k['crease'], k['sift']})

    def test_runtime_loads_on_demand(self):
        with tempfile.TemporaryDirectory() as folder:
            text = L.generate(folder, [machine('sift')], '/yaffs2', area_limit=786432).read_text()
            self.assertIn('const u32 kAreaLimit = 0;', L.generate(folder, [machine('sift')], '/yaffs2').read_text())
        body = lambda head: text[text.index(head):][:text[text.index(head):].index('\n}\n')]
        self.assertIn('const u32 kAreaLimit = 786432;', text)
        # Boot registers from the prefix and places nothing.
        register = body('void register_slot(u32 k) {')
        self.assertNotIn('reserve(', register)
        self.assertNotIn('factory =', register.replace('record.factory =', ''))
        self.assertIn('s.plan = o.plan;', register)
        # The hook posts the job; the job, never the hook or the render path, loads.
        hook = body('void sdk_loader_engine(void* object, u32 track, u32 number, u32 extra, u32 more) {')
        self.assertIn('(kJobs)(0, 0, &residency_job, 0);', hook)
        self.assertNotIn('load(', hook)
        for head in ('void* factory_of(u32 k, u32 index, u32 track) {', 'int proxy_render(void* self'):
            self.assertNotIn('load(', body(head))
            self.assertNotIn('file_', body(head))
        # A render's bookkeeping (clock, peak scan, the audio word) runs on a slot's first
        # renders, then one in kSampled, so a loaded voice renders about as a built-in one.
        render = body('int proxy_render(void* self')
        self.assertIn('const u32 kTracked = 8, kSampled = 64;', text)
        self.assertLess(render.index('if (renders > kTracked && renders % kSampled) return result;'),
                        render.index('sdk_voice_ticks()'))
        self.assertLess(render.index('return result;'), render.index('audio_publish(k);'))
        # A load gives the slot its factory only after the streamed part's CRC and cache sync.
        load = body('void load(u32 k, u32 named) {')
        self.assertLess(load.index('stream_part(file, s.plan, start)'), load.index('s.factory = reinterpret_cast<Factory>'))
        stream = body('u32 stream_part(File* file, const Plan& p, u32 start) {')
        self.assertLess(stream.index('if (f.crc != p.crc) return 4;'), stream.index('sdk_loader_sync(start, start + p.image);'))
        # A release silences the slot's proxies (with interrupts off) before its room is free.
        unload = body('void unload(u32 k) {')
        self.assertLess(unload.index('++s.generation;'), unload.index('STI'))
        self.assertLess(unload.index('STI'), unload.index('release(sdram, s.at);'))
        # Stock only ever holds a proxy, which calls a part only while its generation is current.
        self.assertIn('return &proxies[i];', body('void* factory_of(u32 k, u32 index, u32 track) {'))
        self.assertIn('slots[t.slot].generation == t.generation ? t.object : nullptr;', body('void* live(u32 i) {'))
        self.assertEqual(text.count('reinterpret_cast<const void*>(&forward<'), 7)
        # The audio role answers parameter names from the descriptor, never from a part.
        self.assertIn('if (audio_role) return k < kSlots && i < 8 ? labels[k][i] : "";', text)
        # The GUI role follows the audio word both ways: failure page, then its own again.
        follow = body('void follow_audio() {')
        self.assertIn('displays[k].record = audio ? nullptr : kept[k];', follow)
        # A load that changes a slot's reason announces it: sent at once and held against
        # other slots' count changes, so the GUI's frame catches it (its page switches then).
        self.assertIn('if (changed) audio_announce(k);', load)
        publish = body('void audio_publish(u32 k) {')
        self.assertLess(publish.index('if (held && now - held_at < kHoldTicks) {'), publish.index('} else if (announce) {'))
        self.assertLess(publish.index('STI'), publish.index('(0x8d4d666a)(kAudioId, word)'))
        self.assertIn('kHoldTicks = 300;', text)
        # A project load logs what the companion reader made of the companion.
        self.assertIn('record(kProject, mask, sdk_companion_outcome);', body('void sdk_loader_project(void* project) {'))
        self.assertIn('{"none", "ignored", "stale", "other", "applied"}', text)
        self.assertNotIn('probe', text)

    def test_preloading_places_every_enabled_machine_in_index_order_for_the_benchmark(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIn('const bool kPreload = false;', L.generate(folder, [machine('sift')], '/yaffs2').read_text())
            text = L.generate(folder, [machine('sift')], '/yaffs2', preload=True).read_text()
        body = lambda head: text[text.index(head):][:text[text.index(head):].index('\n}\n')]
        self.assertIn('const bool kPreload = true;', text)
        # At the first job, before what the tracks name: each enabled slot in order, pinned once placed.
        job = body('void residency_job(u32) {')
        self.assertLess(job.index('if (kPreload && jobs == 1) preload();'), job.index('if ((named >> k & 1) && static_cast<int>(s.registered) >= 1'))
        self.assertIn('load(k, named | named_slots() | pinned);', job)
        preload = body('void preload() {')
        self.assertIn('for (u32 k = 0; k < slot_count; ++k) {', preload)
        self.assertIn('if (resident(k)) pinned |= 1u << k;', preload)
        # Stock's diagnostic runs on the GUI role (https://github.com/trappar/xy-forever/issues/75:
        # the audio role's log showed no change from its runs, and every loaded row was
        # missing): that role also plans each audio part and, after its own sections, places
        # them all the same way.
        self.assertIn('if (same(row, kTags[t]) && (audio_role ? t != kGuip : t != kAudp || kPreload))', text)
        place = body('u32 place(const Slot& s, File* file, Placed& o) {')
        self.assertLess(place.index('if (audio_role || kPreload) {'), place.index('if (!audio_role) {'))
        self.assertIn('s.plan = o.plan;', body('void gui_slot(u32 k) {'))
        gui = body('void gui_preload() {')
        self.assertIn('sdram.base = align_up(cursor, kLine);', gui)
        self.assertIn('preload();', gui)
        load_all = body('void gui_load_all() {')
        self.assertLess(load_all.index('gui_slot(k);'), load_all.index('if (kPreload) gui_preload();'))
        # The benchmark's look at a slot reads no file and answers only for one resident on its
        # role; the GUI role hands it to the benchmark only preloading.
        lookup = body('int benchmark_slot(u32 k, const char** id, u32* engine, void* (**factory)(u32)) {')
        self.assertNotIn('file_', lookup)
        self.assertIn('if (k >= slot_count) return 0;', lookup)
        self.assertIn('if (s.off || !synth(s) || static_cast<int>(s.registered) < 1 || s.reason || !resident(k)) return 2;', lookup)
        self.assertIn('*factory = kFactories[k];', lookup)
        self.assertIn('if (kPreload) sdk_benchmark_loaded = benchmark_slot;', body('void sdk_loader_event(u32 kind) {'))
        with self.assertRaises(ValueError):
            L.generate(tempfile.gettempdir(), [machine('sift')], '/yaffs2', preload=1)


@unittest.skipUnless(blackfin_tools(), 'No Blackfin binutils in local/toolchain (set OPXY_TEST_COMPILER)')
class RoundTrip(unittest.TestCase):
    def test_placed_equals_linked_there(self):
        tools = blackfin_tools()
        execute = lambda command: subprocess.run([str(c) for c in command], check=True, capture_output=True,
                                                 text=True).stdout
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name, source in (('body', BODY), ('firmware', FIRMWARE)):
                (folder / f'{name}.s').write_text(source)
                execute([tools['as'], '-o', folder / f'{name}.o', folder / f'{name}.s'])
            execute([tools['ld'], '-e', '0', '-Ttext=0x8d000000', '-o', folder / 'firmware.elf', folder / 'firmware.o'])
            exports = [0x8d000000 if n == '___udivsi3' else 0x8d000002 if n == '_memset' else 0 for n in L.EXPORT_NAMES]
            part = L.link_part(folder, tools, execute, 'body', [folder / 'body.o'], folder / 'firmware.elf', 0x8d100000,
                               0x1000, exports, ['_body_factory', '_body_name'])
            bases = sorted({(kind, base) for _o, kind, base, _i, _a in part['fixups']})
            self.assertEqual(bases, [(L.WORD, L.BASE_PART), (L.WORD, L.BASE_IMPORT), (L.WORD, L.BASE_REQUEST),
                                     (L.LOW, L.BASE_PART), (L.LOW, L.BASE_REQUEST), (L.HIGH, L.BASE_PART),
                                     (L.HIGH, L.BASE_REQUEST), (L.CALL, L.BASE_IMPORT)])
            self.assertEqual(part['requests'], [(L.VOICES, 40, 8)])
            data = L.pack('body', [(b'IDNT', L.encode_idnt('body')), (b'DESC', L.encode_desc(machine().definition)),
                                   (b'REQS', L.encode_reqs(part['requests'])), (b'AUDP', L.encode_part(part))])
            for at in (0x8d100020, 0x8d1234a0, 0x8d1fff00):
                placed = L.place(data, at, at + 0x2000, exports, 'body')
                elf = L.link_at(folder, tools, execute, 'body', [folder / 'body.o'], folder / 'firmware.elf', at, 0x1000)
                linked, bss, _align, symbols = L.image_of(elf, at)
                self.assertEqual((placed['at'], placed['image'], placed['bss']), (at, linked, bss))
                self.assertEqual([b[0] for b in placed['blocks']], [b[1] for b in L.request_blocks(elf)])
                self.assertEqual(placed['entries'][0], symbols['_body_factory']['value'])
            with self.assertRaises(L.Refused) as refusal:
                L.place(data, 0x8e100000, 0x8e102000, exports, 'body')
            self.assertEqual(refusal.exception.reason, 15)
            (folder / 'stray.s').write_text(BODY.replace('.long _memset', '.long _elsewhere'))
            (folder / 'f2.s').write_text(FIRMWARE + '    .global _elsewhere\n_elsewhere:\n    RTS;\n')
            for name in ('stray', 'f2'):
                execute([tools['as'], '-o', folder / f'{name}.o', folder / f'{name}.s'])
            execute([tools['ld'], '-e', '0', '-Ttext=0x8d000000', '-o', folder / 'f2.elf', folder / 'f2.o'])
            with self.assertRaises(ValueError):
                L.link_part(folder, tools, execute, 'stray', [folder / 'stray.o'], folder / 'f2.elf', 0x8d100000,
                            0x1000, exports, ['_body_factory', '_body_name'])

    def test_gui_part_placed_equals_linked_there(self):
        tools = blackfin_tools()
        execute = lambda command: subprocess.run([str(c) for c in command], check=True, capture_output=True,
                                                 text=True).stdout
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name, source in (('body', BODY), ('gui', GUI), ('firmware', FIRMWARE)):
                (folder / f'{name}.s').write_text(source)
                execute([tools['as'], '-o', folder / f'{name}.o', folder / f'{name}.s'])
            execute([tools['ld'], '-e', '0', '-Ttext=0x8d000000', '-o', folder / 'firmware.elf', folder / 'firmware.o'])
            exports = [0x8d000000 if n == '___udivsi3' else 0x8d000002 if n == '_memset' else 0 for n in L.EXPORT_NAMES]
            entries = ['_gui_reset', '_gui_render', '_gui_valid']
            audio = L.link_part(folder, tools, execute, 'body', [folder / 'body.o'], folder / 'firmware.elf', 0x8d100000,
                                0x1000, exports, ['_body_factory', '_body_name'])
            gui = L.link_part(folder, tools, execute, 'gui', [folder / 'gui.o'], folder / 'firmware.elf', 0x8d100000,
                              0x1000, exports, entries)
            self.assertEqual(gui['requests'], [])
            definition = dict(machine().definition, resources={'outputPeakQ31': 5, 'display': DISPLAY})
            data = L.pack('gui', [(b'IDNT', L.encode_idnt('gui')), (b'DESC', L.encode_desc(definition, artwork=('gui', 'gui.svg', 0))),
                                  (b'REQS', L.encode_reqs(audio['requests'], gui=[(L.DISPLAY_STATE, 12, 4)])),
                                  (b'AUDP', L.encode_part(audio)), (b'GUIP', L.encode_part(gui))], flags=L.HAS_GUI_PART)
            for at in (0x8d100020, 0x8d1234a4, 0x8d1fff00):
                placed = L.place_gui(data, at, at + 0x2000, exports, 'gui')
                self.assertEqual(placed['display'], 'part')
                part = placed['part']
                elf = L.link_at(folder, tools, execute, 'gui', [folder / 'gui.o'], folder / 'firmware.elf', part['at'], 0x1000)
                linked, bss, _align, symbols = L.image_of(elf, part['at'])
                self.assertEqual((part['image'], part['bss']), (linked, bss))
                self.assertEqual(part['entries'], [symbols[e]['value'] for e in entries])
            self.assertEqual(L.place_gui(data, 0x8e100000, 0x8e102000, exports, 'gui')['why'], 15)  # calls out of reach


if __name__ == '__main__':
    unittest.main()
