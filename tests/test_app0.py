"""Read-only APP0 container and MFX catalogue inspection on synthetic fixtures and optional stock input."""
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from helpers import INPUTS, ROOT, tiny_image
from lab404.app0 import App0Error, KNOWN_APP0, explain_app0, inspect_app0

STOCK_APP0 = INPUTS/'stock-5.52/SP404MKII_APP0.bin'
BIAS = 0xC0000


def pack_halfwords(halfwords):
    padded = list(halfwords)+([0] if len(halfwords) % 2 else [])
    return b''.join(struct.pack('<I', (padded[i] << 16) | padded[i+1]) for i in range(0, len(padded), 2))


def synthetic_app0(entries=49):
    """Build a minimal structurally valid 0x240000-byte APP0 container with zero vendor bytes."""
    image = bytearray(b'\xff'*0x240000)
    payload = bytes(range(256))*8  # 2048 bytes, multiple of 8
    header = bytearray(0x60)
    header[0x00:0x09] = b'App1_Main'
    header[0x10:0x20] = b'2026/01/01 00:00'
    header[0x20:0x28] = b'0.000001'
    struct.pack_into('<I', header, 0x28, 0x01000001)
    struct.pack_into('<I', header, 0x2C, 0)
    struct.pack_into('<I', header, 0x30, BIAS+0x40)
    header[0x34:0x40] = b'\xff'*12
    struct.pack_into('<6I', header, 0x40, BIAS+0x60, len(payload), 0x01000000, 0, 0x12345678, 0xB6020001)
    struct.pack_into('<2I', header, 0x58, 0, 0xFFFFFFFF)

    image[0x00:0x60] = header
    image[0x60:0x60+len(payload)] = payload
    crc_at = 0x60+len(payload)+12
    image[0x60+len(payload):crc_at] = b'\x00'*12
    crc = zlib.crc32(image[:crc_at]) & 0xFFFFFFFF
    struct.pack_into('<I', image, crc_at, crc)
    tag = b'Synthetic TD003_C0A test container'
    image[crc_at+4:crc_at+52] = tag.ljust(48, b'\x00')

    # 14-byte (4n+2) framed program and 16-byte (4n) framed program in upper-halfword-first order.
    prog_odd = pack_halfwords([0x0A02, 0xFF71, 0x0A02, 0xFF70, 0x0B02, 0x00F8, 0x0001])
    prog_even = pack_halfwords([0x0A02, 0xFF71, 0x0000, 0x0A02, 0xFF70, 0x0B02, 0x00F8, 0x0001])
    comp_zero = struct.pack('<2I', 0, 0)
    comp_delay = struct.pack('<6I', 0x80000000, 0, 0x80054600, 4 << 20, 0, 0)

    cursor = 0x141000

    def place(blob, nominal_len=None):
        nonlocal cursor
        at = cursor
        image[at:at+len(blob)] = blob
        cursor = (at+len(blob)+3) & ~3
        size = len(blob) if nominal_len is None else nominal_len
        desc_at = cursor
        struct.pack_into('<4I', image, desc_at, 0, size, size, BIAS+at)
        cursor += 16
        return BIAS+desc_at

    shared_prog = place(prog_odd, nominal_len=14)
    shared_comp = place(comp_zero)
    delay_prog = place(prog_even, nominal_len=16)
    delay_comp = place(comp_delay)

    cat_at = 0x15D698
    for t in range(entries):
        if t in (0, 45):
            pair = (shared_prog, shared_comp)
        elif t == 2:
            pair = (delay_prog, delay_comp)
        else:
            p = place(pack_halfwords([0x0A02, 0xFF71, t, 0x0A02, 0xFF70, 0x0B02, 0x00F8, 0x0001]), nominal_len=16)
            c = place(comp_zero)
            pair = (p, c)
        struct.pack_into('<2I', image, cat_at+t*8, *pair)
    struct.pack_into('<2I', image, cat_at+entries*8, 0, 0)
    return bytes(image)


class SyntheticApp0(unittest.TestCase):
    def test_known_table_is_sane(self):
        hashes = [entry['sha256'] for entry in KNOWN_APP0]
        self.assertEqual(len(hashes), 5)
        self.assertEqual(len(hashes), len(set(hashes)))
        for entry in KNOWN_APP0:
            self.assertRegex(entry['sha256'], r'^[0-9a-f]{64}$')
            self.assertRegex(entry['source'], r'^\[(DOC|BYTES)\] ')

    def test_rejects_non_app0_inputs(self):
        for bad in (b'', b'not app0', tiny_image(), b'App1_Main'+b'\x00'*200):
            with self.assertRaises(App0Error):
                inspect_app0(bad)

    def test_parses_header_crc_and_catalogue_on_synthetic_container(self):
        report = inspect_app0(synthetic_app0())
        self.assertEqual(report['status'], 'unknown')
        self.assertIsNone(report['version'])
        self.assertTrue(report['crc_ok'])
        self.assertEqual(report['pointer_bias'], BIAS)
        self.assertEqual(report['partition_span'], ['0x000C0000', '0x00300000'])
        self.assertEqual(report['catalogue_offset'], '0x0015D698')
        self.assertEqual(report['catalogue_count'], 49)
        self.assertEqual(report['framing_ok_count'], 49)
        self.assertEqual(report['companion_ok_count'], 49)
        self.assertEqual(report['entries'][0]['shared_with'], [45])
        self.assertEqual(report['entries'][45]['shared_with'], [0])
        self.assertEqual(report['entries'][2]['delay_entries'],
                         [{'word0': '0x80000000', 'slot': 0}, {'word0': '0x80054600', 'slot': 4}])
        self.assertIn('Unknown APP0', explain_app0(report))

    def test_outer_crc_covers_closed_block_and_not_open_catalogue(self):
        raw = bytearray(synthetic_app0())
        raw[0x80] ^= 1
        self.assertFalse(inspect_app0(bytes(raw))['crc_ok'])

        raw2 = bytearray(synthetic_app0())
        raw2[0x150000] ^= 1
        self.assertTrue(inspect_app0(bytes(raw2))['crc_ok'])

    def test_type_selection_and_bounds(self):
        raw = synthetic_app0()
        report = inspect_app0(raw, mfx_type=2)
        self.assertEqual(report['selected']['type'], 2)
        self.assertEqual(len(report['selected']['delay_entries']), 2)
        self.assertIn('type 2', explain_app0(report))
        for out_of_range in (-1, 49):
            with self.assertRaises(App0Error):
                inspect_app0(raw, mfx_type=out_of_range)

    def test_cli_json_and_refusal_codes(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d)/'synthetic_app0.bin'
            bad = Path(d)/'not_app0.bin'
            corrupt = Path(d)/'corrupt_app0.bin'
            raw = bytearray(synthetic_app0())
            good.write_bytes(raw)
            bad.write_bytes(tiny_image())
            raw[0x80] ^= 1
            corrupt.write_bytes(raw)

            res = subprocess.run([sys.executable, '-m', 'lab404', 'inspect-app0', str(good), '--json', '--type', '2'],
                                 cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(res.returncode, 3, res.stderr)
            parsed = json.loads(res.stdout)
            self.assertEqual(parsed['selected']['type'], 2)

            res_bad = subprocess.run([sys.executable, '-m', 'lab404', 'inspect-app0', str(bad)],
                                     cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(res_bad.returncode, 2)
            self.assertIn('refused:', res_bad.stderr)

            res_crc = subprocess.run([sys.executable, '-m', 'lab404', 'inspect-app0', str(corrupt)],
                                     cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(res_crc.returncode, 1)

    def test_knowledge_records_partition_bias_and_companion_tables(self):
        from lab404.knowledge import Knowledge
        facts = {f['id']: f for f in Knowledge().facts}
        self.assertIn('app0.partition-bias', facts)
        self.assertIn('0x000C0060', facts['app0.partition-bias']['claim'])
        self.assertIn('app0.companion-delay-tables', facts)
        self.assertIn('16', facts['app0.companion-delay-tables']['claim'])
        self.assertIn('0x69780', facts['app0.companion-delay-tables']['claim'])


@unittest.skipUnless(STOCK_APP0.exists(), 'APP0 input not present')
class RealApp0(unittest.TestCase):
    def test_stock_552_app0(self):
        report = inspect_app0(STOCK_APP0.read_bytes())
        self.assertEqual(report['status'], 'known')
        self.assertEqual(report['version'], '5.52')
        self.assertTrue(report['crc_ok'])
        self.assertEqual(report['catalogue_count'], 49)
        self.assertEqual(report['framing_ok_count'], 49)
        self.assertEqual(report['companion_ok_count'], 49)
        self.assertEqual(report['zero_companion_count'], 16)
        self.assertEqual(report['entries'][0]['shared_with'], [45])
        self.assertEqual(report['entries'][10]['shared_with'], [37])
        self.assertEqual(report['entries'][12]['shared_with'], [35])
        self.assertEqual(report['entries'][24]['shared_with'], [38])


if __name__ == '__main__':
    unittest.main()
