"""Feasibility (open-xy#36): the boot stub and the core file (tooling/core_file.py)."""
import unittest

from tooling import core_file, loadable
from tooling.pipeline import config


class CoreFile(unittest.TestCase):
    def test_every_build_edit_has_a_place(self):
        """Each always-on edit is kept in the image, moves to the file, or is the L1 hook with a trampoline."""
        profile = config()
        low, high = profile['module_base'], profile['module_base'] + profile['reserved_bytes']
        for p in profile['patches']:
            if 'service' in p or 'profiling' in p:
                continue
            address = int(p['address'], 16)
            if core_file.kept(p):
                continue
            if core_file.L1[0] <= address < core_file.L1[1]:
                self.assertIn(p['symbol'], core_file.TRAMPOLINES, p['address'])
            else:
                self.assertTrue(0x80000000 <= address and address + p['length'] <= 0x90000000, p['address'])
                self.assertFalse(address < high and low < address + p['length'], p['address'])

    def test_stub_entries_touch_no_edit(self):
        for site, before, _symbol in core_file.ENTRIES:
            self.assertEqual(len(bytes.fromhex(before)), 8)
            for p in config()['patches']:
                a = int(p['address'], 16)
                self.assertFalse(a < site + 8 and site < a + p['length'], p['address'])

    def test_the_loadable_area_leaves_the_stub_room(self):
        profile = config()
        self.assertIn(f'__extensions_reserved_end-{core_file.STUB_BYTES:#x}', loadable.AREA_SYMBOLS[1])
        base = core_file.stub_base(profile)
        self.assertEqual(base + core_file.STUB_BYTES, profile['module_base'] + profile['reserved_bytes'] - profile['table_bytes'])


if __name__ == '__main__':
    unittest.main()
