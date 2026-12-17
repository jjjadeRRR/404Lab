"""No firmware, host audio or QEMU needed."""
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from lab404.__main__ import main
from lab404.fault import analyze
from lab404.trials import Meter, compare, stress, chart, validate


class Fault(unittest.TestCase):
    def test_address_validity_and_indirect_symbol(self):
        manifest = dict(payload=dict(address='0x81000000', bytes=64),
                        symbols={'before': '0x81000001', 'near': '0x81000011'})
        report = analyze(0x81000019, 0x81000041, 0x8282, manifest, bfar=0x44, mmfar=0x55)
        self.assertEqual(report['pc']['nearest_symbol'], 'near')
        self.assertEqual(report['pc']['offset'], 8)
        self.assertNotIn('nearest_symbol', report['lr'])
        self.assertEqual(report['bfar'], '0x00000044')
        self.assertEqual(report['mmfar'], '0x00000055')
        self.assertIn('PRECISERR', report['flags'])
        self.assertIn('DACCVIOL', report['flags'])

    def test_imprecise_and_exception_return(self):
        report = analyze(0x1000, 0xFFFFFFFD, 1 << 10, bfar=0x44)
        self.assertNotIn('bfar', report)
        self.assertTrue(report['warnings'])
        self.assertTrue(report['lr']['exc_return'])

    def test_cli_screen_words_are_hex(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(['crash', '--pc', '80000100', '--lr', 'FFFFFFF9', '--cfsr', '02000000']), 0)
        self.assertIn('DIVBYZERO', json.loads(out.getvalue())['flags'])


class Playback(unittest.TestCase):
    def test_stereo_meter_and_channel_loss(self):
        m = Meter()
        m.add([-32768, 0, 0, 300])
        m.add([0, -300])
        a = m.report()
        self.assertEqual(a['peak'], [32768, 300])
        self.assertEqual(a['frames'], 3)
        self.assertEqual(a['rail_samples'], [1, 0])
        self.assertAlmostEqual(a['rms'][1], 244.949, places=2)
        self.assertEqual(compare(a, a, 0), 'match')
        self.assertEqual(compare(a, dict(a, peak=[32768, 0]), 1000), 'changed')

    def test_no_evidence_is_not_a_pass(self):
        m = Meter()
        self.assertEqual(compare(m.report(), m.report(), 0), 'no-stream')
        m.add([0, 0])
        self.assertEqual(compare(m.report(), m.report(), 0), 'silent-reference')
        a = dict(m.report(), peak=[12, 0])
        self.assertEqual(compare(a, dict(a, peak=[13, 0]), 1), 'match')
        self.assertEqual(compare(a, dict(a, peak=[14, 0]), 1), 'changed')


class Fake:
    def __init__(self):
        self.lock = threading.Lock()
        self.meter = None
        self.count = 0

    def malloc_pool(self):
        return dict(biggest=500-self.count*100, free=600, pieces=3, size=1024, start=0)

    def read_u32(self, address):
        return 9

    def hold(self, name):
        self.count += 1
        self.meter.add([0, 10] if self.count == 1 else [0, 0])

    def wait(self, seconds):
        pass

    def release(self, name):
        pass


class Repetition(unittest.TestCase):
    def test_same_unit_first_failure_and_chart(self):
        unit = Fake()
        report = stress(unit, ['PAD1'], 3, min_biggest=350)
        self.assertEqual(unit.count, 2)
        self.assertEqual(report['failure']['iteration'], 2)
        self.assertEqual(report['samples'][-1]['pool']['biggest'], 300)
        self.assertEqual(report['samples'][-1]['audio']['peak'], [0, 0])
        self.assertIsNone(unit.meter)
        self.assertEqual(len(ElementTree.fromstring(chart(report)).findall('{*}polyline')), 2)

    def test_silence_only_on_requested_steps(self):
        report = stress(Fake(), ['PAD1', 'EXIT'], 2, require_audio=[1])
        self.assertEqual(report['failure'], dict(iteration=2, step=1, reason='silence'))

    def test_broken_walk_is_not_a_zero_byte_sample(self):
        unit = Fake()
        unit.malloc_pool = lambda: (_ for _ in ()).throw(RuntimeError('cycle'))
        report = stress(unit, ['PAD1'], 1)
        self.assertIn('cycle', report['failure']['reason'])
        self.assertNotIn('pool', report['samples'][0])
        ElementTree.fromstring(chart(report))

    def test_bad_steps_and_bounds(self):
        for steps in ([], ['NONE'], ['~128'], ['PAD1+'], ['~x']):
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                validate(steps, 2, [])
        with self.assertRaises(ValueError):
            validate(['PAD1'], 0, [])
        validate(['SHIFT+PAD1', 'FILTER+DRIVE', '~1'], 1, [1])

    def test_reject_overwrite(self):
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()), patch('lab404.trials.Emulator') as boot:
            path = Path(d)/'app'
            path.write_bytes(b'original')
            with patch('lab404.trials.Image.load'):
                self.assertEqual(main(['stress', str(path), '--step', 'PAD1', '--svg', str(path)]), 2)
            self.assertEqual(path.read_bytes(), b'original')
            boot.assert_not_called()
