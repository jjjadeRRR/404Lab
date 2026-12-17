"""Synthetic RTOS records and audio packets; no firmware or DM-404 needed."""
import socket
import struct
import unittest
from unittest.mock import Mock, patch

from lab404.emulator import Emulator, MSG_AUDIO


class Pool(unittest.TestCase):
    start = 0x8353A310
    block = 0x202BA8EC
    head = block + 0x20

    def unit(self, pieces):
        # (offset, size) pairs in free-list order, not necessarily address order.
        unit = Emulator(b'')
        control = [0] * 15
        control[5], control[12] = 1024, self.start
        nodes = [self.start + offset + 8 for offset, _ in pieces] + [self.head]
        control[8] = nodes[0]
        memory = {0x80245820: 1, **{self.block + i*4: v for i, v in enumerate(control)}}
        for (offset, size), next_node in zip(pieces, nodes[1:]):
            at = self.start + offset
            memory.update({at: (at + size) | 3, at+4: 0, at+8: next_node})
        unit.words = lambda addr, n: [memory[addr + i*4] for i in range(n)]
        return unit, memory

    def test_fragmented_and_empty(self):
        unit, _ = self.unit([(768, 256), (0, 128), (256, 200)])
        self.assertEqual(unit.malloc_pool(), dict(start=self.start, size=1024, free=584, biggest=256, pieces=3))
        self.assertEqual(self.unit([])[0].malloc_pool()['free'], 0)

    def test_overlap_even_when_total_would_fit(self):
        unit, _ = self.unit([(128, 160), (0, 192)])
        with self.assertRaisesRegex(RuntimeError, 'overlap'):
            unit.malloc_pool()

    def test_repeated_node_stops_immediately(self):
        unit, memory = self.unit([(0, 128)])
        memory[self.start+8] = self.start+8
        with self.assertRaisesRegex(RuntimeError, 'cycle'):
            unit.malloc_pool()

    def test_out_of_bounds_node_is_rejected_before_monitor_read(self):
        unit, memory = self.unit([])
        memory[self.head] = self.start + 1024
        with self.assertRaisesRegex(RuntimeError, 'left the pool'):
            unit.malloc_pool()

    def test_short_piece_cannot_contain_its_free_list_link(self):
        unit, _ = self.unit([(0, 8)])
        with self.assertRaisesRegex(RuntimeError, 'too small'):
            unit.malloc_pool()

    def test_bad_pool_does_not_hide_other_diagnostics(self):
        unit, memory = self.unit([])
        memory[0x80245820] = 0
        unit.process = Mock(pid=0)
        unit.output_tail = lambda: ''
        unit._monitor = lambda command: 'running'
        with patch('lab404.emulator.time.sleep'):
            report = unit.diagnose(include_pool=True)
        self.assertEqual(report['status'], 'running')
        self.assertIn('pool id', report['malloc_pool_error'])
        self.assertNotIn('malloc_pool', report)


class Audio(unittest.TestCase):
    def test_silence_after_sound_does_not_reuse_the_previous_peak(self):
        unit = Emulator(b'')

        def send(payload):
            reader, writer = socket.socketpair()
            with reader, writer:
                unit.sock = reader
                writer.sendall(struct.pack('<BBH', MSG_AUDIO, 0, len(payload)) + payload)
                writer.shutdown(socket.SHUT_WR)
                unit._reader()

        send(struct.pack('<4h', 0, -32768, 0, 0))
        send(bytes(8) + b'\xff')  # incomplete frame is discarded
        self.assertEqual(unit.audio_frames, 4)
        self.assertEqual(unit.audio_peak, 32768)
        self.assertEqual(unit.nonzero_audio_packets, 1)
