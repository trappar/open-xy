"""Feasibility (open-xy#36): a stock patch carried by a machine file and applied at run time.

A kind-6 file `<id>.xymod` holds IDNT and a critical PTCH section: a count, then per edit
its address, length (u16), flags (u16, 0), the stock bytes and the new bytes, padded to 4.
The index `extensions.txt` beside machines.txt lists `<id> on|off`. The loader runtime
(loadable.cpp.in apply_patches) applies every on file's edits on each role at its first
loader event, with the same before/after check a build makes.

    python -m tooling.runtime_patch --service release_floor --set -20 --out <dir>

writes <dir>/<service>.xymod and <dir>/extensions.txt from the profile's audited edits of
that capability (a setting's reviewed choice for a setting edit). No device operations.
"""
import argparse
from pathlib import Path
import struct

from .formats import require
from .loadable import CRITICAL, encode_idnt, pack, pad4, unpack
from .pipeline import config

KIND_EXTENSION = 6
PTCH_WORD = 1 << 8 | CRITICAL  # PTCH 1.0, critical
INDEX = 'extensions.txt'


def encode_ptch(edits):
    """PTCH 1.0 from [(address, before, after)]."""
    out = struct.pack('<I', len(edits))
    for address, before, after in edits:
        require(0 < len(before) == len(after) <= 64, 'An edit is 1-64 bytes, the same before and after')
        out += pad4(struct.pack('<IHH', address, len(before), 0) + before + after)
    return out


def decode_ptch(data):
    count, = struct.unpack_from('<I', data)
    at, edits = 4, []
    for _ in range(count):
        address, length, _flags = struct.unpack_from('<IHH', data, at)
        edits.append((address, data[at + 8:at + 8 + length], data[at + 8 + length:at + 8 + 2 * length]))
        at += 8 + 2 * length + (-(8 + 2 * length) % 4)
    return edits


def service_edits(profile, service, setting=None):
    """The capability's audited edits as (address, stock, new), a setting edit at `setting`."""
    edits = []
    for p in profile['patches']:
        if p.get('service') != service:
            continue
        after = p['after']
        if 'choices' in p:
            require(setting is not None and str(setting) in p['choices'], f'{service} needs a setting: one of its choices')
            after = p['choices'][str(setting)]
        edits.append((int(p['address'], 16), bytes.fromhex(p['before']), bytes.fromhex(after)))
    require(edits, f'No edits for {service}')
    return edits


def pack_patch(id, edits, name=None):
    return pack(id, [(b'IDNT', encode_idnt(name or id)), (b'PTCH', encode_ptch(edits), PTCH_WORD)], kind=KIND_EXTENSION)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--service', required=True)
    parser.add_argument('--set', type=int, dest='setting')
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    edits = service_edits(config(), args.service, args.setting)
    data = pack_patch(args.service, edits)
    require(decode_ptch(dict((t, d) for t, d, _ in unpack(data)['sections'])[b'PTCH']) == edits, 'PTCH round trip')
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f'{args.service}.xymod').write_bytes(data)
    (out / INDEX).write_text(f'{args.service} on\n', encoding='ascii')
    for address, before, after in edits:
        print(f'{address:#010x} {before.hex()} -> {after.hex()}')
    print(f'{out / (args.service + ".xymod")}: {len(data)} bytes')


if __name__ == '__main__':
    main()
