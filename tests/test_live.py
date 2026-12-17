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
