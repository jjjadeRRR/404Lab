"""Offline Cortex-M status decoding for mods/fault_screen. No device access."""

CFSR = {
    0: ('IACCVIOL', 'instruction access violation'), 1: ('DACCVIOL', 'data access violation'),
    3: ('MUNSTKERR', 'memory fault on exception return'), 4: ('MSTKERR', 'memory fault on exception entry'),
    5: ('MLSPERR', 'memory fault saving floating-point state'), 7: ('MMARVALID', 'MMFAR valid'),
    8: ('IBUSERR', 'instruction bus error'), 9: ('PRECISERR', 'precise data bus error'),
    10: ('IMPRECISERR', 'asynchronous data bus error'), 11: ('UNSTKERR', 'bus fault on exception return'),
    12: ('STKERR', 'bus fault on exception entry'), 13: ('LSPERR', 'bus fault saving floating-point state'),
    15: ('BFARVALID', 'BFAR valid'), 16: ('UNDEFINSTR', 'undefined instruction'),
    17: ('INVSTATE', 'invalid execution state'), 18: ('INVPC', 'invalid exception return'),
    19: ('NOCP', 'coprocessor unavailable'), 24: ('UNALIGNED', 'unaligned access'),
    25: ('DIVBYZERO', 'division by zero'),
}
HFSR = {1: ('VECTTBL', 'vector table read failed'), 30: ('FORCED', 'escalated fault'),
        31: ('DEBUGEVT', 'debug event')}


def word(text):
    value = int(text, 16)
    if not 0 <= value <= 0xffffffff:
        raise ValueError('expected a 32-bit hexadecimal word')
    return value


def _locate(value, manifest):
    # The linker exports data as well as code, but no symbol lengths. Never
    # attribute an address to a symbol across a region boundary.
    result = dict(raw=f'0x{value:08X}')
    address = value & ~1
    for name in ('payload', 'flash'):
        if name not in manifest:
            continue
        region = manifest[name]
        start = word(region['address'])
        if start <= address < start + region['bytes']:
            result['region'] = name
            symbols = [(word(v) & ~1, k) for k, v in manifest['symbols'].items()]
            nearest = max((s for s in symbols if start <= s[0] <= address), default=None)
            if nearest:
                result.update(nearest_symbol=nearest[1], offset=address-nearest[0])
            break
    return result


def analyze(pc, lr, cfsr, manifest=None, *, bfar=None, mmfar=None, hfsr=None):
    manifest = manifest or {}
    flags = {name: meaning for bit, (name, meaning) in CFSR.items() if cfsr & (1 << bit)}
    warnings = []
    report = dict(pc=_locate(pc, manifest), lr=_locate(lr, manifest), cfsr=f'0x{cfsr:08X}',
                  flags=flags, warnings=warnings)
    if lr in (0xFFFFFFF1, 0xFFFFFFF9, 0xFFFFFFFD, 0xFFFFFFE1, 0xFFFFFFE9, 0xFFFFFFED):
        report['lr'] = dict(raw=f'0x{lr:08X}', exc_return=True)
    if hfsr is not None:
        report['hfsr'] = f'0x{hfsr:08X}'
        flags.update({name: meaning for bit, (name, meaning) in HFSR.items() if hfsr & (1 << bit)})
    for key, value, valid in (('bfar', bfar, 'BFARVALID'), ('mmfar', mmfar, 'MMARVALID')):
        if value is not None:
            if valid in flags:
                report[key] = f'0x{value:08X}'
            else:
                warnings.append(f'{key} ignored: {valid} is clear')
    if 'IMPRECISERR' in flags:
        warnings.append('The stacked PC may be past the instruction responsible.')
    if flags.keys() & {'MSTKERR', 'STKERR', 'MUNSTKERR', 'UNSTKERR'}:
        warnings.append('The exception frame may be unreliable.')
    if manifest:
        report['manifest_sha256_of_candidate'] = manifest.get('candidate_sha256')
        warnings.append('Check the build hash. A preceding symbol is not proof of function ownership.')
    return report
