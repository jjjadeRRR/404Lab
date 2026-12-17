"""Optional live diagnostics for the Tk preview. No toolkit or display needed at import."""
import hashlib
import json
import math
import re
import time
from collections import deque
from pathlib import Path
from tempfile import NamedTemporaryFile

from .emulator import KNOBS, control_route
from .trials import Meter


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _seconds(n):
    return type(n) in (int, float) and 0 <= n <= 86400 and math.isfinite(n)


def decode(data):
    if not isinstance(data, dict) or data.get('version') != 1 or not _seconds(data.get('duration')):
        raise ValueError('Invalid scenario header')
    duration, events = data['duration'], data.get('events')
    if not duration or not isinstance(events, list) or not 1 <= len(events) <= 10100:
        raise ValueError('Invalid scenario length')
    held, previous = set(), 0
    for event in events:
        if not isinstance(event, list) or len(event) != 3:
            raise ValueError('Invalid event')
        delay, name, value = event
        if not _seconds(delay) or not previous <= delay <= duration or not isinstance(name, str):
            raise ValueError('Invalid event time or name')
        previous = delay
        if name == 'screen':
            valid = not held and isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value)
        elif name == 'VALUE turn':
            valid = type(value) is int and -128 <= value <= 127
        elif name in KNOBS:
            valid = type(value) is int and 0 <= value <= 4095
        else:
            valid = (control_route(name) in ('pad', 'shift', 'key') and isinstance(value, bool)
                     and (name in held) != value)
            if valid:
                held.symmetric_difference_update([name])
        if not valid:
            raise ValueError('Invalid control or unbalanced contact')
    if held:
        raise ValueError('Missing release')
    return duration, list(map(tuple, events))


def _registers(unit, path, report):
    try:
        report['registers'] = unit._monitor('info registers')
    except (OSError, RuntimeError) as error:
        report['monitor_error'] = str(error)
    with NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as f:
        json.dump(report, f, indent=2)
    Path(f.name).replace(path)


def capture(folder, unit, tape, reason, history, peak, worker=None):
    # Persist the last known state even if the monitor is gone or its worker is busy.
    index = getattr(tape, 'index', 0)
    report = dict(reason=reason, timestamp=time.time(), image_sha256=digest(unit.image),
                  screen_sha256=digest(unit.frame), iteration=getattr(tape, 'loop', 0),
                  event=index+1, recent=tape.events[max(0, index-8):index+1], heap=list(history),
                  peak=peak, frames=unit.frames, audio_frames=unit.audio_frames,
                  nonzero_audio_packets=unit.nonzero_audio_packets)
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', prefix='failure-', suffix='.json', dir=folder, delete=False, encoding='utf-8') as f:
        json.dump(report, f, indent=2)
    path = Path(f.name)
    if worker:
        worker.submit(_registers, unit, path, report)
    else:
        _registers(unit, path, report)
    return path


class Tape:
    """Record firmware input edges, including quiet time at each end of the loop."""
    def __init__(self, send):
        self.send = send
        self.waiting = None
        self.events = []
        self.held = {}
        self.recording = self.playing = False

    def checkpoint(self, now, frame):
        if not self.recording or self.held:
            raise ValueError('Record with all controls released to mark a screen.')
        self.note(now, 'screen', digest(frame))

    def load(self, path):
        with Path(path).open('rb') as f:
            raw = f.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError('Scenario exceeds 2 MB')
        try:
            duration, events = decode(json.loads(raw))
        except RecursionError as exc:
            raise ValueError('Scenario too deeply nested') from exc
        self.stop(time.monotonic())
        self.duration, self.events = duration, events

    def save(self, path):
        if not self.events or self.recording:
            raise ValueError('Stop recording a nonempty scenario first.')
        data = dict(version=1, duration=self.duration, events=list(map(list, self.events)))
        decode(data)
        with Path(path).open('x', encoding='utf-8') as f:
            json.dump(data, f, indent=2)

    def record(self, now):
        self.stop(now)
        self.events.clear()
        self.start = now
        self.recording = True

    def note(self, now, name, value):
        if self.recording:
            self.events.append((now-self.start, name, value))
            self._track(name, value)
            if len(self.events) >= 10000:
                self.stop(now)

    def _track(self, name, value):
        if value is True:
            self.held[name] = True
        elif value is False:
            self.held.pop(name, None)

    def stop(self, now):
        if self.recording:
            self.duration = max(.05, now-self.start)
            for name in reversed(self.held):
                self.events.append((self.duration, name, False))
        elif self.playing:
            for name in reversed(self.held):
                self.send(name, False)
        self.waiting = None
        self.held.clear()
        self.recording = self.playing = False

    def play(self, now, count):
        if not self.events or not 1 <= count <= 100:
            raise ValueError('Record a sequence and choose 1–100 repeats.')
        self.stop(now)
        self.start, self.count = now, count
        self.index, self.loop = 0, 1
        self.playing = True

    def tick(self, now, frame=None):
        while self.playing:
            if self.index < len(self.events):
                delay, name, value = self.events[self.index]
                if now < self.start + delay:
                    return
                if name == 'screen':
                    if self.waiting is None:
                        self.waiting = now
                    if now-self.waiting >= 10:
                        self.stop(now)
                        raise TimeoutError('Screen timeout')
                    if frame is None or digest(frame) != value:
                        return
                    self.start = now-delay  # preserve later gaps, never catch up in a burst
                    self.waiting = None
                else:
                    self._track(name, value)
                    self.send(name, value)
                self.index += 1
            elif now < self.start + self.duration:
                return
            elif self.loop == self.count:
                self.stop(now)
            else:
                self.start += self.duration
                self.loop += 1
                self.index = 0


class Diagnostics:
    def __init__(self, preview):
        self.preview = preview
        self.unit = preview.unit
        self.history = deque(maxlen=120)
        self.pending = None
        self.next_heap = self.next_audio = 0
        self.tape = Tape(self._send)
        self.peak = [0, 0]
        self.last_pcm = time.monotonic()
        self.frames = self.unit.audio_frames
        tk, ttk = preview.tk, preview.ttk
        win = self.window = tk.Toplevel(preview.root, bg='#161a22', padx=16, pady=14)
        win.title('404Lab — Diagnostics')
        win.protocol('WM_DELETE_WINDOW', self.close)
        self.heap = preview._label(win, 'Reading heap…', background='#161a22')
        self.heap.pack(anchor='w')
        self.graph = tk.Canvas(win, width=500, height=150, bg='#0b0d12', highlightthickness=0)
        self.graph.pack(pady=8)
        self.audio = preview._label(win, '', background='#161a22')
        self.audio.pack(anchor='w')
        self.bars = tk.Canvas(win, width=500, height=36, bg='#0b0d12', highlightthickness=0)
        self.bars.pack(pady=8)
        row = tk.Frame(win, bg='#161a22')
        row.pack(fill='x')
        self.repeat = tk.StringVar(win, value='1')
        for label, command in [('Record', self.record), ('Stop', self.stop), ('Replay ×', self.play)]:
            ttk.Button(row, text=label, command=command, style='Preview.TButton').pack(side='left', padx=3)
        ttk.Spinbox(row, from_=1, to=100, textvariable=self.repeat, width=5).pack(side='left', padx=6)
        tools = tk.Frame(win, bg='#161a22')
        tools.pack(fill='x', pady=(8, 0))
        for label, command in [('Mark screen', self.mark), ('Save JSON', lambda: self.file(True)),
                               ('Load JSON', lambda: self.file(False))]:
            ttk.Button(tools, text=label, command=command, style='Preview.TButton').pack(side='left', padx=3)
        self.status = preview._label(win, 'Record panel actions, then stop and replay.', background='#161a22')
        self.status.configure(wraplength=490)
        self.status.pack(anchor='w', pady=(10, 0))
        self._meter()

    def file(self, save):
        self.stop()
        dialog = self.preview.dialog
        choose = dialog.asksaveasfilename if save else dialog.askopenfilename
        path = choose(parent=self.window, defaultextension='.json', filetypes=[('Scenario', '*.json')])
        if not path or self.preview.diagnostics is not self:
            return
        try:
            if save:
                self.tape.save(path)
            else:
                self.tape.load(path)
            self.status.configure(text=f'{"Saved" if save else "Loaded"} · {len(self.tape.events)} events')
        except FileExistsError:
            self.status.configure(text='Choose a new file name; existing files are protected.')
        except (ValueError, OSError) as exc:
            self.status.configure(text=str(exc)[:120])

    def mark(self):
        try:
            self.tape.checkpoint(time.monotonic(), self.unit.frame)
        except ValueError as exc:
            self.status.configure(text=str(exc))

    def fail(self, reason):
        from .gui import _session_path
        folder = (self.preview.state_path or _session_path()).parent/'failures'
        self.stop()
        try:
            path = capture(folder, self.unit, self.tape, reason, self.history, self.peak, self.preview.worker)
            message = f'{reason} · {path}'
        except OSError as exc:
            message = f'{reason} · Report failed: {exc}'
        self.status.configure(text=message)
        self.preview.notice = message

    def _send(self, name, value):
        ui = self.preview
        if name == 'VALUE turn':
            ui._turn(value)
        elif isinstance(value, bool):
            (ui.controls.press if value else ui.controls.release)(name, 'replay')
        else:
            ui._set_knob(name, value)

    def stop(self):
        self.tape.stop(time.monotonic())
        self.status.configure(text=f'Stopped · {len(self.tape.events)} events')

    def record(self):
        self.stop()
        if self.preview.controls.active:
            self.status.configure(text='Release all controls before recording.')
        else:
            self.tape.record(time.monotonic())
            self.preview.panel.focus_set()

    def play(self):
        self.stop()
        if self.preview.controls.active:
            self.status.configure(text='Release all controls before replay.')
            return
        try:
            self.last_pcm = time.monotonic()
            self.tape.play(self.last_pcm, int(self.repeat.get()))
        except ValueError:
            self.status.configure(text='Record a sequence and choose 1–100 repeats.')

    def _meter(self):
        with self.unit.lock:
            old, self.unit.meter = self.unit.meter, Meter()
        if old is None:
            return
        self.peak = old.peak
        state = 'No stream' if not old.frames else 'PCM' if any(old.peak) else 'Silence'
        self.audio.configure(text=f'{state}   ·   L {old.peak[0]}    R {old.peak[1]}   ·   before host volume')
        self.bars.delete('all')
        for y, peak in zip((3, 21), old.peak):
            self.bars.create_rectangle(0, y, 500*peak/32768, y+12, fill='#55d8ac', outline='')

    def _plot(self, pool):
        self.history.append(pool)
        self.heap.configure(text=f'Free {pool["free"]:,} B (blue)   ·   Largest {pool["biggest"]:,} B (orange)   ·   {pool["pieces"]} pieces')
        self.graph.delete('all')
        for key, color in [('free', '#59b8ff'), ('biggest', '#ffa354')]:
            points = [(498-4*i, 148-146*p[key]/p['size']) for i, p in enumerate(reversed(self.history))]
            if len(points) > 1:
                self.graph.create_line(*points, fill=color, width=2)
            x, y = points[0]
            self.graph.create_oval(x-2, y-2, x+2, y+2, fill=color)

    def tick(self, now):
        if self.unit.disconnected.is_set():
            self.fail('DM-404 disconnected')
            self.close()
            return
        tape = self.tape
        if tape.recording:
            marks = sum(name == 'screen' for _, name, _ in tape.events)
            self.status.configure(text=f'Recording · {len(tape.events)} events · {marks} screens · {now-tape.start:.1f} s')
        if tape.playing:
            if self.frames != self.unit.audio_frames:
                self.frames, self.last_pcm = self.unit.audio_frames, now
            if now-self.last_pcm >= 5:
                self.fail('PCM stalled for 5 s')
                return
            try:
                tape.tick(now, self.unit.frame)
            except TimeoutError as exc:
                self.fail(str(exc))
                return
            label = 'Waiting for screen' if tape.waiting is not None else 'Replaying'
            self.status.configure(text=f'{label} {tape.loop}/{tape.count}' if tape.playing else 'Replay complete')
        if now >= self.next_audio:
            self.next_audio = now + .15
            self._meter()
        if self.pending and self.pending.done():
            try:
                self._plot(self.pending.result())
            except (RuntimeError, OSError, ValueError) as error:
                self.heap.configure(text=f'Heap unavailable: {str(error)[:55]}')
                self.history.clear()
                self.graph.delete('all')
            self.pending = None
        if not self.pending and now >= self.next_heap and not self.preview.job:
            self.next_heap = now + 1
            self.pending = self.preview.worker.submit(self.unit.malloc_pool)

    def close(self):
        self.stop()
        if self.pending:
            self.pending.cancel()
        with self.unit.lock:
            self.unit.meter = None
        self.preview.diagnostics = None
        self.window.destroy()
