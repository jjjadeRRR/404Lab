"""Optional live diagnostics for the Tk preview. No toolkit or display needed at import."""
import time
from collections import deque

from .trials import Meter


class Tape:
    """Record firmware input edges, including quiet time at each end of the loop."""
    def __init__(self, send):
        self.send = send
        self.events = []
        self.held = {}
        self.recording = self.playing = False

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
        self.held.clear()
        self.recording = self.playing = False

    def play(self, now, count):
        if not self.events or not 1 <= count <= 100:
            raise ValueError('Record a sequence and choose 1–100 repeats.')
        self.stop(now)
        self.start, self.count = now, count
        self.index, self.loop = 0, 1
        self.playing = True

    def tick(self, now):
        while self.playing:
            if self.index < len(self.events):
                delay, name, value = self.events[self.index]
                if now < self.start + delay:
                    return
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
        self.status = preview._label(win, 'Record panel actions, then stop and replay.', background='#161a22')
        self.status.pack(anchor='w', pady=(10, 0))
        self._meter()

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
            self.tape.play(time.monotonic(), int(self.repeat.get()))
        except ValueError:
            self.status.configure(text='Record a sequence and choose 1–100 repeats.')

    def _meter(self):
        with self.unit.lock:
            old, self.unit.meter = self.unit.meter, Meter()
        if old is None:
            return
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
            self.close()
            return
        tape = self.tape
        if tape.recording:
            self.status.configure(text=f'Recording · {len(tape.events)} events · {now-tape.start:.1f} s')
        if tape.playing:
            tape.tick(now)
            self.status.configure(text=f'Replaying {tape.loop}/{tape.count}' if tape.playing else 'Replay complete')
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
