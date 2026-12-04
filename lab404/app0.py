"""Read-only inspection of SP-404MKII APP0 (BMC) containers and open MFX DSP catalogues.

404Lab never builds or modifies APP0 images (docs/SAFETY.md). Only an exact full-file SHA-256 match counts as known.
"""
import hashlib
import struct
import zlib

HEADER_SIZE = 0x60
TRAILER_SIZE = 0x40
DSP_REGION_START = 0x140000
DSP_REGION_LIMIT = 0x160000
MIN_CATALOGUE_ENTRIES = 32

KNOWN_APP0 = (
    {
        'sha256': '3e35ff30137f741a715566e205384f9b434ca7ac3847e247bad3f0c9c8a2bd23',
        'version': '5.52',
        'source': '[BYTES] hash of SP404MKII_APP0.bin from the Roland 5.52 update held by the project owner',
    },
    {
        'sha256': '7615f712602583fc8fb5f333d815fa8cac0fae43293fc1f67692c4c77e100e27',
        'version': '5.50',
        'source': '[BYTES] hash of SP404MKII_APP0.bin from the Roland 5.50 update held by the project owner',
    },
    {
        'sha256': '5aafc135f015ad86443f97ec484f3957128930ca1f18bf310d881cfe47d06312',
        'version': '5.01',
        'source': '[BYTES] hash of SP404MKII_APP0.bin from the Roland 5.01 update held by the project owner',
    },
    {
        'sha256': '88b49c1ea530eeafeecdc3802ecbdacb737d9aeff336e2dfc637e4f3b4bee07c',
        'version': '4.04',
        'source': '[BYTES] hash of SP404MKII_APP0.bin from the Roland 4.04 update held by the project owner',
    },
    {
        'sha256': '8757010d031f817c8a84614bb616de320e80157109211d47310176afcbf91471',
        'version': '3.02',
        'source': '[BYTES] hash of SP404MKII_APP0.bin from the Roland 3.02 update held by the project owner',
    },
)


class App0Error(ValueError):
    pass


def _valid_descriptor(raw, ptr, bias):
    off = ptr - bias
    if off < DSP_REGION_START or off > DSP_REGION_LIMIT - 16 or off % 4 != 0:
        return None
    zero, size1, size2, src_ptr = struct.unpack_from('<4I', raw, off)
    src_off = src_ptr - bias
    padded = (size1 + 3) & ~3
    if zero != 0 or size1 == 0 or size1 != size2 or size1 % 2 != 0:
        return None
    if src_off < DSP_REGION_START or src_off + padded > DSP_REGION_LIMIT:
        return None
    return off, size1, src_off


def _find_catalogue(raw, bias):
    limit = min(DSP_REGION_LIMIT, len(raw)) - 8
    offset = DSP_REGION_START
    while offset <= limit - MIN_CATALOGUE_ENTRIES * 8:
        count = 0
        cursor = offset
        while cursor <= limit:
            p_ptr, c_ptr = struct.unpack_from('<2I', raw, cursor)
            if p_ptr == 0 and c_ptr == 0:
                if count >= MIN_CATALOGUE_ENTRIES:
                    return offset, count
                break
            if _valid_descriptor(raw, p_ptr, bias) is None or _valid_descriptor(raw, c_ptr, bias) is None:
                break
            count += 1
            cursor += 8
        offset += 4
    raise App0Error('MFX catalogue not found in open DSP region')


def _check_framing(raw, src_off, size):
    nwords = (size + 3) // 4
    words = struct.unpack_from(f'<{nwords}I', raw, src_off)
    halfwords = [half for word in words for half in ((word >> 16) & 0xFFFF, word & 0xFFFF)]
    body = halfwords[:size // 2]
    filler_ok = (size % 4 == 0) or (halfwords[-1] == 0)
    return (
        len(body) >= 7
        and body[:2] == [0x0A02, 0xFF71]
        and body[-5:] == [0x0A02, 0xFF70, 0x0B02, 0x00F8, 0x0001]
        and filler_ok
    )


def _parse_companion(raw, src_off, size):
    if size < 8 or size % 8 != 0:
        return False, []
    pairs = [struct.unpack_from('<2I', raw, src_off + i) for i in range(0, size, 8)]
    ok = (
        pairs[-1] == (0, 0)
        and all((w1 & 0xFFFFF) == 0 and (w0 & 0x7FF00000) == 0 for w0, w1 in pairs)
    )
    entries = [{'word0': f'0x{w0:08X}', 'slot': w1 >> 20} for w0, w1 in pairs if (w0, w1) != (0, 0)]
    return ok, entries


def inspect_app0(raw, mfx_type=None):
    if len(raw) < DSP_REGION_LIMIT or raw[:10] != b'App1_Main\x00':
        raise App0Error('not a valid APP0 container')

    name = raw[:16].split(b'\x00', 1)[0].decode('ascii', 'replace')
    timestamp = raw[0x10:0x20].split(b'\x00', 1)[0].decode('ascii', 'replace')
    header_version = raw[0x20:0x28].split(b'\x00', 1)[0].decode('ascii', 'replace')
    entry, _, flash_entry = struct.unpack_from('<3I', raw, 0x28)
    flash_payload, payload_size, load_address, _, check_50, control_word, _, _ = struct.unpack_from('<8I', raw, 0x40)

    trailer_at = HEADER_SIZE + payload_size
    if payload_size == 0 or payload_size % 8 != 0 or trailer_at + TRAILER_SIZE > len(raw):
        raise App0Error('APP0 payload bounds invalid')
    pointer_bias = flash_payload - HEADER_SIZE
    if pointer_bias <= 0 or pointer_bias >= len(raw):
        raise App0Error('APP0 pointer bias out of range')

    crc_at = trailer_at + 12
    stored_crc = struct.unpack_from('<I', raw, crc_at)[0]
    calculated_crc = zlib.crc32(raw[:crc_at]) & 0xFFFFFFFF
    crc_ok = (stored_crc == calculated_crc) and (raw[trailer_at:crc_at] == b'\x00' * 12)
    build_tag = raw[crc_at + 4 : trailer_at + TRAILER_SIZE].split(b'\x00', 1)[0].decode('ascii', 'replace')

    cat_off, cat_count = _find_catalogue(raw, pointer_bias)
    entries = []
    pair_blobs = []
    for index in range(cat_count):
        p_ptr, c_ptr = struct.unpack_from('<2I', raw, cat_off + index * 8)
        _, p_size, p_src = _valid_descriptor(raw, p_ptr, pointer_bias)
        _, c_size, c_src = _valid_descriptor(raw, c_ptr, pointer_bias)
        prog_bytes = raw[p_src : p_src + p_size]
        comp_bytes = raw[c_src : c_src + c_size]
        comp_ok, delay_entries = _parse_companion(raw, c_src, c_size)
        pair_blobs.append((prog_bytes, comp_bytes))
        entries.append({
            'type': index,
            'program_offset': f'0x{p_src:08X}',
            'program_size': p_size,
            'program_sha256': hashlib.sha256(prog_bytes).hexdigest(),
            'framing_ok': _check_framing(raw, p_src, p_size),
            'companion_offset': f'0x{c_src:08X}',
            'companion_size': c_size,
            'companion_ok': comp_ok,
            'delay_entries': delay_entries,
            'shared_with': [],
        })

    for i, blob in enumerate(pair_blobs):
        entries[i]['shared_with'] = [j for j, other in enumerate(pair_blobs) if j != i and other == blob]

    if mfx_type is not None and not (0 <= mfx_type < cat_count):
        raise App0Error(f'MFX type {mfx_type} out of range 0..{cat_count - 1}')

    digest = hashlib.sha256(raw).hexdigest()
    known = next((item for item in KNOWN_APP0 if item['sha256'] == digest), None)
    report = {
        'status': 'known' if known else 'unknown',
        'sha256': digest,
        'size': len(raw),
        'version': known['version'] if known else None,
        'source': known['source'] if known else None,
        'header': {
            'name': name,
            'timestamp': timestamp,
            'header_version': header_version,
            'entry': f'0x{entry:08X}',
            'flash_entry_offset': f'0x{flash_entry:08X}',
            'flash_payload_offset': f'0x{flash_payload:08X}',
            'payload_size': payload_size,
            'load_address': f'0x{load_address:08X}',
            'check_50': f'0x{check_50:08X}',
            'control_word': f'0x{control_word:08X}',
        },
        'pointer_bias': pointer_bias,
        'partition_span': [f'0x{pointer_bias:08X}', f'0x{pointer_bias + len(raw):08X}'],
        'crc_ok': crc_ok,
        'stored_crc32': f'0x{stored_crc:08X}',
        'calculated_crc32': f'0x{calculated_crc:08X}',
        'build_tag': build_tag,
        'catalogue_offset': f'0x{cat_off:08X}',
        'catalogue_count': cat_count,
        'framing_ok_count': sum(1 for e in entries if e['framing_ok']),
        'companion_ok_count': sum(1 for e in entries if e['companion_ok']),
        'zero_companion_count': sum(1 for e in entries if not e['delay_entries']),
        'entries': entries,
    }
    if mfx_type is not None:
        report['selected'] = entries[mfx_type]
    return report


def explain_app0(report):
    head = (
        f'Known stock APP0 {report["version"]}, exact match. {report["source"]}'
        if report['status'] == 'known'
        else f'Unknown APP0 container, SHA-256 {report["sha256"]}. Read-only inspection only; never flash modified APP0.'
    )
    crc_line = (
        f'Outer CRC-32: {"ok" if report["crc_ok"] else "MISMATCH"} '
        f'(stored {report["stored_crc32"]}, calculated {report["calculated_crc32"]}; covers header + closed block + 12 zero bytes only)'
    )
    cat_line = (
        f'MFX catalogue: {report["catalogue_count"]} entries at {report["catalogue_offset"]} '
        f'(bias 0x{report["pointer_bias"]:X}, framing {report["framing_ok_count"]}/{report["catalogue_count"]}, '
        f'companion {report["companion_ok_count"]}/{report["catalogue_count"]}, '
        f'{report["zero_companion_count"]} zero-companion types)'
    )
    lines = [head, crc_line, cat_line]
    if 'selected' in report:
        sel = report['selected']
        lines.append(
            f'Selected type {sel["type"]}: program {sel["program_size"]} B at {sel["program_offset"]} '
            f'(framing_ok={sel["framing_ok"]}), companion {sel["companion_size"]} B at {sel["companion_offset"]} '
            f'({len(sel["delay_entries"])} delay entries, shared_with={sel["shared_with"]})'
        )
    return '\n'.join(lines)
