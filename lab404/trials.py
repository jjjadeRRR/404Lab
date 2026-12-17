"""One-boot stress runs and paired DM-404 stereo level comparisons."""
import math
import time
from pathlib import Path

from .emulator import BLANK_DRIVE, MAIN_PAGE_WORD, Emulator, control_route
from .image import Image
from .observe import do_step, _join_filter_drive


class Meter:
    """Windowed, constant-space measurement on the reader, before host queue drops."""
    def __init__(self):
        self.frames = 0
        self.peak = [0, 0]
        self.squares = [0, 0]
        self.rails = [0, 0]

    def add(self, samples):
        self.frames += len(samples)//2
        for i in range(2):
            channel = samples[i::2]
            self.peak[i] = max(self.peak[i], max(map(abs, channel), default=0))
            self.squares[i] += sum(x*x for x in channel)
            self.rails[i] += channel.count(32767) + channel.count(-32768)

    def report(self):
        return dict(frames=self.frames, peak=self.peak, rail_samples=self.rails,
                    rms=[round(math.sqrt(s/max(1, self.frames)), 3) for s in self.squares])


def measure(unit, step):
    meter = Meter()
    with unit.lock:
        unit.meter = meter
    try:
        do_step(unit, step)
    finally:
        with unit.lock:
            unit.meter = None
    return meter.report()


def compare(base, candidate, tolerance):
    if not base['frames'] or not candidate['frames']:
        return 'no-stream'
    if not any(base['peak']):
        return 'silent-reference'
    for a, b in zip(base['peak'], candidate['peak']):
        if bool(a) != bool(b) or abs(a-b) > tolerance:
            return 'changed'
    return 'match'


def validate(steps, repeat, require_audio):
    if not steps or not 1 <= repeat <= 10000 or repeat*len(steps) > 10000:
        raise ValueError('expected 1..10000 total steps')
    if any(not 1 <= index <= len(steps) for index in require_audio):
        raise ValueError('audio checks use one-based step numbers')
    for step in steps:
        if step.startswith('~'):
            if not -128 <= int(step[1:]) <= 127:
                raise ValueError('VALUE step outside signed byte range')
        elif any(control_route(key) not in ('shift', 'key', 'pad') for key in _join_filter_drive(step.split('+'))):
            raise ValueError(f'not a pressable control sequence: {step}')


def stress(unit, steps, repeat, *, min_biggest=0, require_audio=()):
    """Capture a baseline and each completed step, stopping at the first missed condition."""
    validate(steps, repeat, require_audio)
    started = time.monotonic()
    samples = []
    report = dict(steps=steps, repeat=repeat, samples=samples, failure=None)

    def record(iteration, index, step=None):
        row = dict(iteration=iteration, step=index)
        samples.append(row)
        reason = None
        try:
            if step is not None:
                audio = row['audio'] = measure(unit, step)
                if not audio['frames']:
                    reason = 'no-stream'
                elif index in require_audio and not any(audio['peak']):
                    reason = 'silence'
            row['page'] = unit.read_u32(MAIN_PAGE_WORD)
            pool = row['pool'] = unit.malloc_pool()
            if pool['biggest'] < min_biggest and not reason:
                reason = 'below minimum contiguous bytes'
        except (RuntimeError, OSError) as exc:
            row['error'] = str(exc)
            reason = reason or str(exc) or type(exc).__name__
        row['seconds'] = round(time.monotonic()-started, 3)
        if reason:
            report['failure'] = dict(iteration=iteration, step=index, reason=reason)
        return not reason

    if record(0, 0):
        for iteration in range(1, repeat+1):
            for index, step in enumerate(steps, 1):
                if not record(iteration, index, step):
                    return report
    return report


def chart(report):
    rows = [r for r in report['samples'] if 'pool' in r]
    duration = max(report['samples'][-1]['seconds'], .001)
    ceiling = max((r['pool']['size'] for r in rows), default=1)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 320">',
           '<rect width="820" height="320" fill="white"/>',
           '<text x="20" y="23">DM-404 heap (bytes)</text>',
           f'<text x="10" y="61">{ceiling}</text>',
           '<path d="M90 55V275H795" fill="none" stroke="black"/>',
           f'<text x="90" y="300">0 s</text><text x="675" y="300">{duration:.3f} s</text>']
    for key, color, x in [('free', '#1260a0', 310), ('biggest', '#bb4c00', 445)]:
        points = ' '.join(f'{90+700*r["seconds"]/duration:.2f},{275-220*r["pool"][key]/ceiling:.2f}' for r in rows)
        svg.append(f'<text x="{x}" y="23" fill="{color}">{key}</text>')
        if points:
            svg.append(f'<polyline points="{points}" stroke="{color}" fill="none" stroke-width="2"/>')
    if report['failure']:
        svg.append('<text x="610" y="23" fill="red">Run stopped</text>')
    return '\n'.join(svg + ['</svg>'])


def run(args):
    validate(args.step, args.repeat, getattr(args, 'require_audio', []))
    if args.command == 'stress' and args.min_biggest < 0:
        raise ValueError('minimum contiguous bytes cannot be negative')
    if args.command == 'audio-diff' and not 0 <= args.tolerance <= 32768:
        raise ValueError('invalid peak tolerance')
    if getattr(args, 'svg', None) and Path(args.svg).exists():
        raise ValueError('choose a new SVG path')
    base = Image.load(args.file)
    drive = Path(args.drive) if args.drive else BLANK_DRIVE
    sd = Path(args.sd) if args.sd else None

    def session(image, action):
        with Emulator(image.raw, drive=drive, sd_card=sd) as unit:
            if not unit.wait_for_main():
                raise RuntimeError('main screen not ready')
            return action(unit)

    if args.command == 'stress':
        report = session(base, lambda unit: stress(unit, args.step, args.repeat, min_biggest=args.min_biggest,
                                                   require_audio=args.require_audio))
        report.update(image_sha256=base.sha256, min_biggest=args.min_biggest, require_audio=args.require_audio)
        if args.svg:
            with open(args.svg, 'x', encoding='utf-8') as f:
                f.write(chart(report))
        return report, int(bool(report['failure']))

    candidate = Image.load(args.candidate)
    def capture(unit):
        return [measure(unit, step) for _ in range(args.repeat) for step in args.step]

    first, second = session(base, capture), session(candidate, capture)
    rows = [dict(iteration=i//len(args.step)+1, step=args.step[i % len(args.step)], base=a, candidate=b,
                 verdict=compare(a, b, args.tolerance)) for i, (a, b) in enumerate(zip(first, second))]
    verdicts = {row['verdict'] for row in rows}
    code = 1 if 'changed' in verdicts else 0 if verdicts == {'match'} else 2
    return dict(base_sha256=base.sha256, candidate_sha256=candidate.sha256, peak_tolerance=args.tolerance, samples=rows), code
