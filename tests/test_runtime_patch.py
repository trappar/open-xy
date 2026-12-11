"""Feasibility (open-xy#36): a capability's edits carried by a kind-6 machine file."""
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from tooling import loadable, runtime_patch as patch
from tooling.pipeline import config


class RuntimePatch(unittest.TestCase):
    def test_release_floor_file_holds_the_audited_edits(self):
        edits = patch.service_edits(config(), 'release_floor', -20)
        self.assertEqual(edits, [(0x8d50e226, bytes.fromhex('01da10004d620000'), bytes.fromhex('01dacc0ccdcc0000')),
                                 (0x8d50e232, bytes.fromhex('0060'), bytes.fromhex('2860'))])
        data = patch.pack_patch('release_floor', edits)
        file = loadable.unpack(data)
        self.assertEqual((file['id'], file['kind'], file['stock_os']), ('release_floor', patch.KIND_EXTENSION, loadable.STOCK_OS))
        sections = {tag: (body, word) for tag, body, word in file['sections']}
        self.assertEqual(sections[b'PTCH'][1], 1 << 8 | loadable.CRITICAL)
        self.assertEqual(patch.decode_ptch(sections[b'PTCH'][0]), edits)
        zeroed = data[:12] + bytes(4) + data[16:]
        self.assertEqual(struct.unpack_from('<I', data, 12)[0], zlib.crc32(zeroed))
        self.assertEqual(struct.unpack_from('<I', data, 8)[0], len(data))

    def test_a_setting_edit_needs_a_reviewed_choice(self):
        with self.assertRaisesRegex(ValueError, 'needs a setting'):
            patch.service_edits(config(), 'release_floor')
        with self.assertRaisesRegex(ValueError, 'needs a setting'):
            patch.service_edits(config(), 'release_floor', -10)

    def test_command_writes_the_file_and_index(self):
        with tempfile.TemporaryDirectory() as out:
            patch.main(['--service', 'release_floor', '--set', '-48', '--out', out])
            self.assertEqual((Path(out) / patch.INDEX).read_text(), 'release_floor on\n')
            self.assertTrue((Path(out) / 'release_floor.xymod').is_file())


if __name__ == '__main__':
    unittest.main()
