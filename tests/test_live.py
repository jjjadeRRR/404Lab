import unittest
from lab404.live import Tape


class Recording(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.tape = Tape(lambda *event: self.sent.append(event))

    def test_chord_knob_and_repeat_keep_relative_timing(self):
        t = self.tape
        t.record(10)
        t.note(11, 'SHIFT', True)
        t.note(12, 'CTRL1', 42)
        t.note(13, 'VALUE turn', -1)
        t.note(14, 'SHIFT', False)
        t.stop(15)
        t.play(20, 2)
        t.tick(20.9)
        self.assertFalse(self.sent)
        t.tick(24)
        self.assertEqual(self.sent, [('SHIFT', True), ('CTRL1', 42), ('VALUE turn', -1), ('SHIFT', False)])
        t.tick(25.5)
        self.assertEqual(len(self.sent), 4)
        t.tick(30)
        self.assertEqual(self.sent[:4], self.sent[4:])
        self.assertFalse(t.playing)

    def test_cancel_releases_only_replay_contacts(self):
        t = self.tape
        t.record(0)
        t.note(0, 'PAD1', True)
        t.stop(1)
        t.play(2, 1)
        t.tick(2)
        t.stop(2.1)
        t.tick(4)
        self.assertEqual(self.sent, [('PAD1', True), ('PAD1', False)])
        t.play(5, 1)
        t.tick(6)
        self.assertEqual(self.sent[:2], self.sent[2:])

    def test_empty_and_out_of_range(self):
        t = self.tape
        self.assertRaises(ValueError, t.play, 0, 1)
        t.record(0)
        t.note(1, 'VALUE turn', 1)
        t.stop(2)
        for n in (0, 101):
            self.assertRaises(ValueError, t.play, 3, n)


class Scenarios(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'route.json'
        self.sent = []
        self.t = Tape(lambda *event: self.sent.append(event))
        self.t.record(0)
        self.t.checkpoint(1, b'expected')
        self.t.note(2, 'PAD1', True)
        self.t.note(3, 'PAD1', False)
        self.t.stop(4)

    def test_roundtrip_wait_preserves_following_delays(self):
        t = self.t
        t.save(self.path)
        original = list(t.events)
        t.events.clear()
        t.load(self.path)
        self.assertEqual(t.events, original)
        t.play(0, 2)
        t.tick(3, b'wrong')
        self.assertTrue(t.waiting)
        t.tick(5, b'expected')
        self.assertFalse(self.sent)
        t.tick(6, b'other')
        self.assertEqual(self.sent, [('PAD1', True)])
        t.tick(9, b'other')
        self.assertTrue(t.waiting)
        self.assertEqual(t.loop, 2)

    def test_timeout_prevents_later_actions(self):
        self.t.play(0, 1)
        self.t.tick(1, b'wrong')
        with self.assertRaises(TimeoutError):
            self.t.tick(12, b'wrong')
        self.assertFalse(self.t.playing)
        self.assertFalse(self.sent)

    def test_bad_json_does_not_replace_recording(self):
        import json
        events = list(self.t.events)
        for bad in ([[1,'BAD',True]], [[1,'PAD1',True]], [[1,'PAD1',1]], [[2,'CTRL1',1],[1,'CTRL1',2]],
                    [[1,'VALUE turn',128]], [[float('nan'),'CTRL1',1]], [[1,'screen','bad']]):
            self.path.write_text(json.dumps(dict(version=1, duration=4, events=bad)), encoding='utf-8')
            with self.assertRaises(ValueError):
                self.t.load(self.path)
            self.assertEqual(self.t.events, events)

    def test_report_contains_failure_without_raw_screen(self):
        import json
        from lab404.live import capture
        from unittest.mock import Mock
        unit = Mock(frame=b'secret', image=b'firmware', frames=10, audio_frames=4, nonzero_audio_packets=2)
        unit._monitor.side_effect = OSError('gone')
        self.t.play(0, 1)
        path = capture(self.path.parent, unit, self.t, 'lost', [], [1, 2])
        report = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(report['reason'], 'lost')
        self.assertEqual(report['iteration'], 1)
        self.assertNotIn('secret', path.read_text(encoding='utf-8'))
        self.assertIn('monitor_error', report)

    def test_watchdog_stops_replay_on_stalled_pcm(self):
        from unittest.mock import Mock
        from lab404.live import Diagnostics
        d = Diagnostics.__new__(Diagnostics)
        d.unit = Mock(audio_frames=24, frame=b'expected')
        d.unit.disconnected.is_set.return_value = False
        d.tape = self.t
        d.frames, d.last_pcm = 24, 0
        d.fail = Mock(side_effect=lambda reason: d.tape.stop(5))
        self.t.play(0, 1)
        d.tick(5)
        d.fail.assert_called_once_with('PCM stalled for 5 s')
        self.assertFalse(self.sent)

    def test_save_cannot_replace_existing_file(self):
        self.path.write_bytes(b'original')
        with self.assertRaises(FileExistsError):
            self.t.save(self.path)
        self.assertEqual(self.path.read_bytes(), b'original')
