#!/usr/bin/env python3
"""Disc Studio: metadata-driven DVD inspection and movie export (no Python dependencies)."""
from __future__ import annotations
import argparse
import ctypes
import ctypes.util
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
ROOT = Path(__file__).resolve().parent
SECTOR = 2048
LANGUAGES = {
    'en': 'English',
    'eng': 'English',
    'fr': 'French',
    'fra': 'French',
    'fre': 'French',
    'es': 'Spanish',
    'spa': 'Spanish',
    'de': 'German',
    'deu': 'German',
    'ger': 'German',
    'it': 'Italian',
    'ita': 'Italian',
    'ja': 'Japanese',
    'jpn': 'Japanese',
    'zh': 'Chinese',
    'zho': 'Chinese',
    'chi': 'Chinese',
    'ko': 'Korean',
    'kor': 'Korean',
    'pt': 'Portuguese',
    'por': 'Portuguese',
    'nl': 'Dutch',
    'nld': 'Dutch',
    'dut': 'Dutch',
    'ru': 'Russian',
    'rus': 'Russian',
    'ar': 'Arabic',
    'ara': 'Arabic',
    'sv': 'Swedish',
    'swe': 'Swedish',
    'da': 'Danish',
    'dan': 'Danish',
    'fi': 'Finnish',
    'fin': 'Finnish',
    'no': 'Norwegian',
    'nor': 'Norwegian',
    'pl': 'Polish',
    'pol': 'Polish',
    'cs': 'Czech',
    'ces': 'Czech',
    'el': 'Greek',
    'ell': 'Greek',
    'he': 'Hebrew',
    'heb': 'Hebrew',
    'hi': 'Hindi',
    'hin': 'Hindi',
    'th': 'Thai',
    'tha': 'Thai',
    'tr': 'Turkish',
    'tur': 'Turkish',
    'hu': 'Hungarian',
    'hun': 'Hungarian',
    'ro': 'Romanian',
    'ron': 'Romanian',
    'uk': 'Ukrainian',
    'ukr': 'Ukrainian',
    'vi': 'Vietnamese',
    'vie': 'Vietnamese',
}
AUDIO_FORMATS = {
    0: ('ac3', 128),
    2: ('mp2', 448),
    3: ('mp2', 448),
    4: ('pcm_dvd', 160),
    6: ('dts', 136),
    7: ('sdds', 144),
}
PRESETS = ('ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium', 'slow', 'slower', 'veryslow')
CANCELLED = False
CHILD = None


class BackendError(ValueError):
    pass


class Cancelled(BackendError):
    pass


def emit(event, **fields):
    print(json.dumps({'event': event, **fields}, ensure_ascii=False), flush=True)


def cancelled():
    if CANCELLED:
        raise Cancelled('Cancelled. Source files were not changed; no final output was published.')


def handle_cancel(_signum, _frame):
    global CANCELLED
    CANCELLED = True
    if CHILD is not None and CHILD.poll() is None:
        try:
            CHILD.terminate()
        except ProcessLookupError:
            pass


def checked_run(args, timeout=30):
    global CHILD
    cancelled()
    try:
        CHILD = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            stdout, stderr = CHILD.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            CHILD.kill()
            CHILD.communicate()
            raise BackendError(f'{Path(args[0]).name} timed out after {timeout}s.') from exc
        cancelled()
        if CHILD.returncode:
            raise BackendError(f'{Path(args[0]).name} failed: {stderr[-3000:].strip()}')
        return stdout
    except OSError as exc:
        raise BackendError(f'Cannot run {Path(args[0]).name}: {exc}') from exc
    finally:
        if CHILD is not None:
            if CHILD.poll() is None:
                CHILD.terminate()
                try:
                    CHILD.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    CHILD.kill()
                    CHILD.wait()
            CHILD = None


def language(code):
    code = (code or '').strip().lower()
    if code in ('', 'und', 'xx', 'zz', '\x00\x00'):
        return ('Unknown language', '', False)
    return (LANGUAGES.get(code, f'Language {code.upper()}'), code, True)


def need(data, offset, count):
    if offset < 0 or count < 0 or offset + count > len(data):
        raise BackendError('Truncated or corrupt DVD IFO metadata (out-of-bounds field).')
    return data[offset:offset + count]


def u16(data, offset):
    return int.from_bytes(need(data, offset, 2), 'big')


def u32(data, offset):
    return int.from_bytes(need(data, offset, 4), 'big')


def dvd_time(data):

    def bcd(value):
        if value & 15 > 9 or value >> 4 > 9:
            raise BackendError('Invalid BCD time in DVD metadata.')
        return (value >> 4) * 10 + (value & 15)
    hours, minutes, seconds = (bcd(x) for x in data[:3])
    frames = bcd(data[3] & 63)
    rate_code = data[3] >> 6
    if minutes >= 60 or seconds >= 60 or (rate_code not in (1, 3) and any(data)):
        raise BackendError('Invalid DVD playback time or frame rate.')
    rate = {1: 25, 3: 30000 / 1001}.get(rate_code, 25)
    if frames >= math.ceil(rate):
        raise BackendError('Invalid frame count in DVD playback time.')
    return hours * 3600 + minutes * 60 + seconds + frames / rate


def parse_ifo(data: bytes, vts: int) -> list[dict]:
    """Read VTS title/PGC/program/cell maps and language attributes, never stream order.

    Layout: libdvdread 6.1.3 ifo_types.h. Audio physical stream mapping and
    widescreen subpicture mapping: libdvdnav vmget.c. Complex navigation is
    surfaced as unsupported rather than flattened into an incorrect movie.
    """
    if len(data) < 768 or data[:12] != b'DVDVIDEO-VTS':
        raise BackendError('Not a valid DVD title-set IFO file.')
    video = need(data, 512, 2)
    height = 576 if video[0] >> 4 & 3 == 1 else 480
    width = {0: 720, 1: 704, 2: 352, 3: 352}[video[1] >> 2 & 3]
    if video[1] >> 2 & 3 == 3:
        height //= 2
    widescreen = video[0] >> 2 & 3 == 3
    audio_count = u16(data, 514)
    sub_count = u16(data, 596)
    if audio_count > 8 or sub_count > 32:
        raise BackendError('Invalid DVD track counts.')
    attrs = [need(data, 516 + i * 8, 8) for i in range(audio_count)]
    sub_attrs = [need(data, 598 + i * 6, 6) for i in range(sub_count)]
    pgcit = u32(data, 204) * SECTOR
    if not pgcit:
        raise BackendError('DVD has no title program-chain table.')
    count = u16(data, pgcit)
    if not 1 <= count <= 999:
        raise BackendError('Invalid program-chain count.')
    need(data, pgcit, u32(data, pgcit + 4) + 1)
    chains = []
    for i in range(count):
        entry = pgcit + 8 + i * 8
        offset = pgcit + u32(data, entry + 4)
        header = need(data, offset, 236)
        programs, cell_count = (header[2], header[3])
        program_map = list(need(data, offset + u16(header, 230), programs))
        if not program_map or any((p < 1 or p > cell_count for p in program_map)) or program_map != sorted(set(program_map)):
            raise BackendError('Invalid DVD program map.')
        cells = []
        supported, reasons = (True, [])
        if header[162] or header[163]:
            supported = False
            reasons.append('Random/shuffle or still-frame program chains require DVD navigation and cannot be exported safely.')
        for c in range(cell_count):
            cell = need(data, offset + u16(header, 232) + c * 24, 24)
            first, last = (u32(cell, 8), u32(cell, 20))
            if last < first:
                raise BackendError('Invalid DVD cell sector range.')
            if cell[0] & 52:
                supported = False
                reasons.append('Interleaved or multi-angle cells require a navigation-aware ripper; this title is disabled.')
            if cell[1] & 64 or cell[2] or cell[3]:
                supported = False
                reasons.append('Still-frame or cell-command navigation is unsupported for a reliable single-file export.')
            cells.append({'number': c + 1, 'first_sector': first, 'last_sector': last, 'duration': dvd_time(cell[4:8])})
        audio = []
        for slot, attr in enumerate(attrs):
            control = u16(header, 12 + slot * 2)
            if not control & 32768:
                continue
            fmt = attr[0] >> 5
            codec, base = AUDIO_FORMATS.get(fmt, ('unknown', None))
            if base is None:
                supported = False
                reasons.append('Unrecognized DVD audio codec.')
                continue
            physical = control >> 8 & 7
            lang, code, identified = language(attr[2:4].decode('ascii', errors='ignore') if attr[0] >> 2 & 3 == 1 else '')
            role = {1: 'Main audio', 2: 'Audio description', 3: 'Director commentary', 4: 'Director commentary'}.get(attr[5], 'Unspecified role')
            audio.append({
                'id': hex(base + physical),
                'language': lang,
                'language_code': code,
                'identified': identified,
                'language_source': 'DVD IFO metadata' if identified else 'Not labeled on DVD',
                'codec': codec,
                'channels': (attr[1] & 7) + 1,
                'description': role,
                'default': False,
                'slot': slot,
                'physical_stream': physical,
            })
        english = [a for a in audio if a['language_code'] == 'en' and a['description'] != 'Director commentary']
        if len(english) == 1:
            english[0]['default'] = True
        subs = []
        for slot, attr in enumerate(sub_attrs):
            control = u32(header, 28 + slot * 4)
            if not control & 2147483648:
                continue
            physical = control >> (16 if widescreen else 24) & 31
            lang, code, identified = language(attr[2:4].decode('ascii', errors='ignore') if attr[0] & 3 == 1 else '')
            desc = {
                1: 'Normal captions',
                2: 'Large captions',
                3: 'Children’s captions',
                5: 'Closed captions',
                9: 'Forced captions',
                13: 'Director commentary',
            }.get(attr[5], 'DVD subtitles')
            subs.append({
                'id': hex(32 + physical),
                'language': lang,
                'language_code': code,
                'identified': identified,
                'description': desc,
                'codec': 'dvd_subtitle',
                'exportable': False,
                'unavailable_reason': 'DVD subtitle export is not supported yet.',
            })
        chapters = []
        for n, start in enumerate(program_map):
            end = program_map[n + 1] - 1 if n + 1 < len(program_map) else cell_count
            chapters.append({
                'number': n + 1,
                'start': sum((c['duration'] for c in cells[:start - 1])),
                'duration': sum((c['duration'] for c in cells[start - 1:end])),
                'first_cell': start,
                'last_cell': end,
            })
        chains.append({
            'pgc': i + 1,
            'duration': dvd_time(header[4:8]),
            'audio': audio,
            'subtitles': subs,
            'cells': cells,
            'chapters': chapters,
            'supported': supported,
            'warnings': list(dict.fromkeys(reasons)),
        })
    table = u32(data, 200) * SECTOR
    mappings = []
    if table:
        title_count = u16(data, table)
        table_end = table + u32(data, table + 4) + 1
        need(data, table, table_end - table)
        if not 1 <= title_count <= 999:
            raise BackendError('Invalid DVD title count.')
        offsets = [table + u32(data, table + 8 + i * 4) for i in range(title_count)] + [table_end]
        for n in range(title_count):
            if offsets[n] < table + 8 + title_count * 4 or offsets[n + 1] < offsets[n] or (offsets[n + 1] - offsets[n]) % 4:
                raise BackendError('Invalid DVD title/chapter pointers.')
            pairs = [(u16(data, j), u16(data, j + 2)) for j in range(offsets[n], offsets[n + 1], 4)]
            mappings.append(pairs)
    else:
        mappings = [[(i + 1, ch['number']) for ch in chain['chapters']] for i, chain in enumerate(chains)]
    titles = []
    for n, pairs in enumerate(mappings, 1):
        if not pairs:
            continue
        if any((p < 1 or p > len(chains) for p, _ in pairs)):
            raise BackendError('Invalid title program-chain reference.')
        pgc = pairs[0][0]
        chain = chains[pgc - 1]
        title = {
            **chain,
            'audio': [dict(x) for x in chain['audio']],
            'subtitles': [dict(x) for x in chain['subtitles']],
            'id': n,
            'vts': vts,
            'vts_title': n,
            'name': f'Title {n} · VTS {vts:02d} / PGC {pgc}',
            'subtitle_warning': 'DVD subtitle languages are listed for identification. Their export is not supported yet.',
            'width': width,
            'height': height,
            'aspect': '16:9' if widescreen else '4:3',
            'resolutions': [{'id': 'original', 'label': f'Original · {width} × {height}'}] + [{'id': str(w), 'label': f'{w} pixels wide · preserve aspect'} for w in (640, 480, 320) if w < width],
        }
        if len({p for p, _ in pairs}) > 1:
            title['supported'] = False
            title['warnings'] = chain['warnings'] + ['This title spans several program chains; navigation-aware extraction is required.']
        else:
            if any((program < 1 or program > len(chain['chapters']) for _, program in pairs)):
                raise BackendError('Invalid title chapter program reference.')
            programs = [program for _, program in pairs]
            if programs != sorted(set(programs)):
                title['supported'] = False
                title['warnings'] = chain['warnings'] + ['Nonlinear chapter navigation is unsupported.']
            first = chain['chapters'][programs[0] - 1]['first_cell']
            cells = chain['cells'][first - 1:]
            title['cells'] = cells
            chapters = []
            for j, program in enumerate(programs):
                start = chain['chapters'][program - 1]['first_cell']
                end = chain['chapters'][programs[j + 1] - 1]['first_cell'] - 1 if j + 1 < len(programs) else len(chain['cells'])
                chapters.append({
                    'number': j + 1,
                    'start': sum((c['duration'] for c in chain['cells'][first - 1:start - 1])),
                    'duration': sum((c['duration'] for c in chain['cells'][start - 1:end])),
                    'first_cell': start,
                    'last_cell': end,
                })
            title['chapters'] = chapters
            title['duration'] = sum((c['duration'] for c in cells))
        titles.append(title)
    return titles


class DVDReader:
    """Minimal, typed binding to installed libdvdread; file/block ownership stays here."""

    def __init__(self, source):
        name = ctypes.util.find_library('dvdread')
        if not name:
            raise BackendError('libdvdread is missing. Run the setup command shown by doctor.')
        self.lib = ctypes.CDLL(name)
        self.lib.DVDOpen.argtypes = [ctypes.c_char_p]
        self.lib.DVDOpen.restype = ctypes.c_void_p
        self.lib.DVDClose.argtypes = [ctypes.c_void_p]
        self.lib.DVDClose.restype = None
        self.lib.DVDOpenFile.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.lib.DVDOpenFile.restype = ctypes.c_void_p
        self.lib.DVDCloseFile.argtypes = [ctypes.c_void_p]
        self.lib.DVDCloseFile.restype = None
        self.lib.DVDFileSize.argtypes = [ctypes.c_void_p]
        self.lib.DVDFileSize.restype = ctypes.c_ssize_t
        self.lib.DVDReadBytes.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        self.lib.DVDReadBytes.restype = ctypes.c_ssize_t
        self.lib.DVDReadBlocks.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p]
        self.lib.DVDReadBlocks.restype = ctypes.c_ssize_t
        self.handle = None
        self.saved_stdout = os.dup(1)
        sys.stdout.flush()
        os.dup2(2, 1)
        try:
            self.handle = self.lib.DVDOpen(os.fsencode(source))
            if not self.handle:
                raise BackendError(f'Cannot open DVD source: {source}. Check the disc, permissions and libdvdcss.')
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.handle:
            self.lib.DVDClose(self.handle)
            self.handle = None
        if self.saved_stdout is not None:
            ctypes.CDLL(None).fflush(None)
            os.dup2(self.saved_stdout, 1)
            os.close(self.saved_stdout)
            self.saved_stdout = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def ifo(self, vts):
        handle = self.lib.DVDOpenFile(self.handle, vts, 0)
        if not handle:
            raise BackendError(f'Cannot read IFO metadata for title set {vts}.')
        try:
            size = self.lib.DVDFileSize(handle) * SECTOR
            if not 0 < size <= 32 * 1024 * 1024:
                raise BackendError('Invalid IFO size.')
            buffer = ctypes.create_string_buffer(size)
            got = self.lib.DVDReadBytes(handle, buffer, size)
            if got <= 0:
                raise BackendError('Could not read DVD IFO data.')
            return buffer.raw[:got]
        finally:
            self.lib.DVDCloseFile(handle)

    def extract(self, vts, cells, destination, progress):
        handle = self.lib.DVDOpenFile(self.handle, vts, 3)
        if not handle:
            raise BackendError(f'Cannot open video data for title set {vts}.')
        try:
            total = sum((c['last_sector'] - c['first_sector'] + 1 for c in cells))
            size = self.lib.DVDFileSize(handle)
            buffer = ctypes.create_string_buffer(128 * SECTOR)
            done = 0
            last_update = 0
            with open(destination, 'xb') as out:
                for cell in cells:
                    if cell['last_sector'] >= size:
                        raise BackendError('DVD cell references missing VOB data. The backup may be incomplete.')
                    pos = cell['first_sector']
                    while pos <= cell['last_sector']:
                        cancelled()
                        count = min(128, cell['last_sector'] - pos + 1)
                        got = self.lib.DVDReadBlocks(handle, pos, count, buffer)
                        if got != count:
                            raise BackendError(f'DVD read error at sector {pos}; the disc may be damaged.')
                        out.write(buffer.raw[:got * SECTOR])
                        done += got
                        pos += got
                        if time.monotonic() - last_update > 0.2 or done == total:
                            progress(done / total * 35, 'Reading selected DVD chapters')
                            last_update = time.monotonic()
        finally:
            self.lib.DVDCloseFile(handle)


def map_disc_titles(vmg, titles):
    """Use VMG TT_SRPT disc-global title order; do not invent it from VTS order."""
    if len(vmg) < 256 or vmg[:12] != b'DVDVIDEO-VMG':
        raise BackendError('Invalid DVD disc-manager IFO metadata.')
    table = u32(vmg, 196) * SECTOR
    if not table:
        raise BackendError('DVD has no global title table.')
    count = u16(vmg, table)
    if not 1 <= count <= 999:
        raise BackendError('Invalid disc title count.')
    need(vmg, table + 8, count * 12)
    mapped = []
    for i in range(count):
        entry = need(vmg, table + 8 + i * 12, 12)
        local = next((t for t in titles if t['vts'] == entry[6] and t['vts_title'] == entry[7]), None)
        if local is None:
            raise BackendError('Disc title table refers to a missing title set.')
        title = {
            **local,
            'id': i + 1,
            'name': f'Title {i + 1} · VTS {entry[6]:02d} / local title {entry[7]}',
            'audio': [dict(a) for a in local['audio']],
            'warnings': list(local['warnings']),
        }
        if entry[0] & 64 or entry[1] != 1:
            title['supported'] = False
            title['warnings'].append('Multi-angle or random/multiple-PGC disc titles require a navigation-aware exporter.')
        mapped.append(title)
    return mapped


def normalize_source(source):
    path = Path(source).expanduser().resolve()
    if not path.exists():
        raise BackendError(f'Source does not exist or is not accessible: {path}')
    if path.is_dir() and path.name.upper() == 'VIDEO_TS':
        path = path.parent
    return path


def probe_file(path):
    return json.loads(checked_run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)], 60))


def scan_source(source: str) -> dict:
    path = normalize_source(source)
    warnings = []
    fingerprint = hashlib.sha256()
    vmg = None
    if path.is_dir() or path.is_block_device() or path.suffix.lower() == '.iso':
        titles = []
        if path.is_dir():
            video = next((p for p in (path / 'VIDEO_TS', path / 'video_ts', path) if list(p.glob('VTS_*_0.IFO')) or list(p.glob('vts_*_0.ifo'))), None)
            if video is None:
                raise BackendError('No DVD title-set IFO files found. Choose a DVD folder, VIDEO_TS folder, ISO or video file.')
            files = sorted(list(video.glob('VTS_*_0.IFO')) + list(video.glob('vts_*_0.ifo')))
            for file in files:
                cancelled()
                match = re.fullmatch('VTS_(\\d{2})_0\\.IFO', file.name, re.I)
                if match:
                    ifo_data = file.read_bytes()
                    fingerprint.update(ifo_data)
                    titles.extend(parse_ifo(ifo_data, int(match[1])))
            manager = next((p for p in (video / 'VIDEO_TS.IFO', video / 'video_ts.ifo') if p.exists()), None)
            if manager:
                vmg = manager.read_bytes()
                fingerprint.update(vmg)
            else:
                warnings.append('Title-set-only backup: languages and chapter order come from each title-set IFO; disc menu metadata is absent.')
            label = path.name
        else:
            with DVDReader(str(path)) as dvd:
                vmg = dvd.ifo(0)
                fingerprint.update(vmg)
                if vmg[:12] != b'DVDVIDEO-VMG':
                    raise BackendError('Source is not a readable DVD-Video disc or ISO.')
                for vts in range(1, u16(vmg, 62) + 1):
                    cancelled()
                    ifo_data = dvd.ifo(vts)
                    fingerprint.update(ifo_data)
                    titles.extend(parse_ifo(ifo_data, vts))
            label = path.name
        if not titles:
            raise BackendError('No playable DVD titles were found.')
        if vmg is not None:
            titles = map_disc_titles(vmg, titles)
        else:
            for n, title in enumerate(titles, 1):
                title['id'] = n
                title['name'] = f'Local title {title['vts_title']} · VTS {title['vts']:02d} / PGC {title['pgc']}'
        for title in titles:
            warnings.extend(title['warnings'])
            if any((a['codec'] == 'dts' for a in title['audio'])):
                warnings.append('Samsung QN90D does not play DTS audio. Choose AAC or Dolby Digital conversion for DTS tracks.')
        main = max((t for t in titles if t['supported']), key=lambda t: t['duration'], default=None)
        return {
            'source': str(path),
            'source_type': 'dvd',
            'label': label,
            'titles': titles,
            'main_title': main['id'] if main else None,
            'fingerprint': fingerprint.hexdigest(),
            'warnings': list(dict.fromkeys(warnings)),
        }
    probe = probe_file(path)
    video = next((s for s in probe.get('streams', []) if s['codec_type'] == 'video' and (not s.get('disposition', {}).get('attached_pic'))), None)
    if not video:
        raise BackendError('The selected file has no video stream.')
    audio = []
    subs = []
    for s in probe['streams']:
        if s['codec_type'] not in ('audio', 'subtitle'):
            continue
        lang, code, known = language(s.get('tags', {}).get('language', ''))
        track = {
            'id': f'stream:{s['index']}',
            'language': lang,
            'language_code': code,
            'identified': known,
            'codec': s['codec_name'],
            'channels': s.get('channels', 0),
            'description': s.get('tags', {}).get('title', 'Media file metadata'),
            'language_source': 'File metadata' if known else 'Not labeled in file',
            'default': False,
        }
        (audio if s['codec_type'] == 'audio' else subs).append(track)
    english = [a for a in audio if a['language_code'] in ('en', 'eng') and 'comment' not in a['description'].lower()]
    if len(english) == 1:
        english[0]['default'] = True
    duration = float(probe.get('format', {}).get('duration', 0))
    chapter_data = json.loads(checked_run(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', str(path)]))
    chapters = [{
        'number': i + 1,
        'start': float(c['start_time']),
        'duration': float(c['end_time']) - float(c['start_time']),
    } for i, c in enumerate(chapter_data.get('chapters', []))]
    if not chapters:
        chapters = [{'number': 1, 'start': 0.0, 'duration': duration}]
    width, height = (video['width'], video['height'])
    title = {
        'id': 1,
        'name': path.stem,
        'duration': duration,
        'width': width,
        'height': height,
        'audio': audio,
        'subtitles': subs,
        'chapters': chapters,
        'supported': True,
        'warnings': [],
        'video_stream': video['index'],
        'video_codec': video['codec_name'],
        'resolutions': [{'id': 'original', 'label': f'Original · {width} × {height}'}] + [{'id': str(w), 'label': f'{w} pixels wide · preserve aspect'} for w in (1280, 960, 720, 640, 480, 320) if w < width],
    }
    if any((not a['identified'] for a in audio)):
        warnings.append('Some audio has no language tag. Preview it before selecting; no language is inferred from track order.')
    stat = path.stat()
    fingerprint.update(f'{path}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}'.encode())
    return {
        'source': str(path),
        'source_type': 'file',
        'label': path.name,
        'titles': [title],
        'main_title': 1,
        'fingerprint': fingerprint.hexdigest(),
        'warnings': warnings,
    }


def capabilities() -> dict:
    tools = {tool: shutil.which(tool) for tool in ('ffmpeg', 'ffprobe', 'dvdbackup', 'ffplay')}
    tools['libdvdread'] = ctypes.util.find_library('dvdread')
    tools['libdvdcss'] = ctypes.util.find_library('dvdcss')
    encoders = checked_run(['ffmpeg', '-hide_banner', '-encoders']) if tools['ffmpeg'] else ''

    def has(name):
        return bool(re.search(r'^\s*[A-Z.]{6}\s+' + re.escape(name) + r'\s', encoders, re.M))
    original = {'id': 'copy', 'label': 'Original audio · no quality loss'}
    audio = [original] + ([{'id': 'aac', 'label': 'AAC · compatible'}] if has('aac') else []) + ([{'id': 'ac3', 'label': 'Dolby Digital (AC-3)'}] if has('ac3') else [])
    profiles = []
    if tools['ffmpeg'] and tools['ffprobe']:
        profiles.append({
            'id': 'original-mkv',
            'label': 'Original quality · MKV',
            'extension': 'mkv',
            'description': 'Preserves original video and selected audio. DVD MPEG-2 with Dolby Digital works on QN90D; convert DTS audio to AAC or Dolby Digital.',
            'video_codec': 'copy',
            'quality_values': [],
            'presets': [],
            'audio_codecs': audio,
            'subtitle_copy': True,
        })
        if has('aac'):
            profiles.append({
                'id': 'stereo-mkv',
                'label': 'Stereo playback · MKV',
                'extension': 'mkv',
                'description': 'Keeps the original video and mixes surround audio to stereo, including the dialogue channel. Recommended for ordinary speakers, headphones and TV speakers.',
                'video_codec': 'copy',
                'quality_values': [],
                'presets': [],
                'audio_codecs': [{'id': 'aac', 'label': 'AAC · compatible'}],
                'default_audio_codec': 'aac',
                'default_channels': 'stereo',
                'subtitle_copy': True,
            })
        if has('libx264') and has('aac'):
            for ext in ('mp4', 'mkv'):
                profiles.append({
                    'id': f'h264-{ext}',
                    'label': f'Compatible H.264 · {ext.upper()}',
                    'extension': ext,
                    'description': 'Creates an H.264 movie. Smaller files; encoding takes longer. AAC audio works on the QN90D.',
                    'video_codec': 'libx264',
                    'default_quality': 18 if ext == 'mp4' else 20,
                    'default_preset': 'veryfast' if ext == 'mp4' else 'medium',
                    'quality_values': [{
                        'id': n,
                        'label': f'{n} · ' + ('higher quality' if n < 20 else 'balanced' if n <= 23 else 'smaller file'),
                    } for n in range(16, 29)],
                    'presets': [{'id': p, 'label': p.capitalize()} for p in PRESETS],
                    'audio_codecs': audio if ext == 'mkv' else [a for a in audio if a['id'] == 'aac'],
                    'subtitle_copy': ext == 'mkv',
                })
    return {
        'profiles': profiles,
        'default_profile': next((name for name in ('h264-mp4', 'stereo-mkv')
                                 if any(p['id'] == name for p in profiles)), 'original-mkv'),
        'preview_available': has('libx264') and has('aac'),
        'tools': tools,
        'channel_options': [{'id': 'original', 'label': 'Original channels'}, {'id': 'stereo', 'label': 'Stereo · 2 channels'}],
    }


def devices():
    result = []
    mount_data = []
    try:
        mount_data = json.loads(checked_run(['findmnt', '-J', '-o', 'SOURCE,TARGET,FSTYPE'])).get('filesystems', [])
    except (BackendError, json.JSONDecodeError):
        pass

    def flatten(items):
        for item in items:
            yield item
            yield from flatten(item.get('children', []))
    mounts = list(flatten(mount_data))
    for sysdev in sorted(Path('/sys/class/block').glob('sr*')):
        path = f'/dev/{sysdev.name}'
        model = (sysdev / 'device/model').read_text().strip() if (sysdev / 'device/model').exists() else 'DVD drive'
        mount = next((m.get('target', '') for m in mounts if m.get('source') == path), '')
        result.append({
            'path': path,
            'label': f'{model} · {path}',
            'mounted': mount,
            'readable': os.access(path, os.R_OK),
            'scan_path': path if os.access(path, os.R_OK) else mount or path,
        })
    return {'devices': result}


def _select_title(config, scan):
    try:
        ident = int(config.get('title', scan.get('main_title') or scan['titles'][0]['id']))
    except (ValueError, TypeError, IndexError) as exc:
        raise BackendError('Select a valid movie title.') from exc
    title = next((t for t in scan['titles'] if t['id'] == ident), None)
    if not title:
        raise BackendError('Selected title no longer exists. Scan the source again.')
    if not title.get('supported', True):
        raise BackendError('This title has unsupported DVD navigation: ' + ' '.join(title.get('warnings', [])))
    return title


def validate_config(config: dict, scan: dict, caps: dict) -> dict:
    c = dict(config)
    if c.get('source_fingerprint') and c['source_fingerprint'] != scan.get('fingerprint'):
        raise BackendError('The source changed after scanning. Scan again to identify the current titles and audio languages.')
    title = _select_title(c, scan)
    c['title'] = title['id']
    c['source'] = scan['source']
    c['source_type'] = scan.get('source_type', 'dvd')
    default_profile = 'original-mkv' if str(c.get('output', '')).lower().endswith('.mkv') else caps.get('default_profile', 'original-mkv')
    profile = next((p for p in caps['profiles'] if p['id'] == c.get('profile', default_profile)), None)
    if profile is None:
        raise BackendError('Selected output profile is not available on this computer.')
    c['profile'] = profile['id']
    audio = c.get('audio')
    if audio is None:
        audio = [a['id'] for a in title['audio'] if a.get('default')]
    if not isinstance(audio, list) or not audio or len(audio) != len(set(audio)) or any((a not in {t['id'] for t in title['audio']} for a in audio)):
        raise BackendError('Select one or more available audio tracks. Unknown languages must be previewed and selected explicitly.')
    c['audio'] = audio
    default = c.get('default_audio') or audio[0]
    if default not in audio:
        raise BackendError('Default audio must be one of the selected tracks.')
    c['default_audio'] = default
    subs = c.get('subtitles', [])
    if not isinstance(subs, list) or len(subs) != len(set(subs)) or any((s not in {t['id'] for t in title['subtitles']} for s in subs)):
        raise BackendError('Selected subtitles are no longer available. Scan again.')
    if subs and any((t.get('exportable') is False for t in title['subtitles'] if t['id'] in subs)):
        raise BackendError('DVD bitmap subtitle export is unavailable until palette-aware handling is implemented. Choose no subtitles.')
    if subs and (not profile['subtitle_copy']):
        raise BackendError('This MP4 profile cannot contain DVD bitmap subtitles. Choose MKV or no subtitles.')
    if subs and scan.get('source_type') == 'file' and any((s.get('codec') not in ('dvd_subtitle', 'subrip', 'ass', 'ssa', 'hdmv_pgs_subtitle', 'webvtt') for s in title['subtitles'] if s['id'] in subs)):
        raise BackendError('One of the selected subtitle formats cannot be copied reliably into MKV.')
    c['subtitles'] = subs
    try:
        start = int(c.get('chapter_start', 1))
        end = int(c.get('chapter_end', len(title['chapters'])))
    except (ValueError, TypeError) as exc:
        raise BackendError('Chapter selection must use whole chapter numbers.') from exc
    if not 1 <= start <= end <= len(title['chapters']):
        raise BackendError('Chapter range is outside the available chapters.')
    c['chapter_start'] = start
    c['chapter_end'] = end
    audio_codec = c.get('audio_codec') or profile.get('default_audio_codec') or ('copy' if profile['video_codec'] == 'copy' else 'aac')
    if audio_codec not in {a['id'] for a in profile['audio_codecs']}:
        raise BackendError('Selected audio codec is unavailable for this profile.')
    if profile['extension'] == 'mp4' and audio_codec == 'copy':
        raise BackendError('Choose AAC audio for the MP4 compatibility profile.')
    if audio_codec == 'copy' and any((t['codec'] in ('pcm_dvd', 'sdds', 'unknown') for t in title['audio'] if t['id'] in audio)):
        raise BackendError('Selected audio cannot be copied into this container. Choose AAC or Dolby Digital conversion.')
    c['audio_codec'] = audio_codec
    default_channels = profile.get('default_channels', 'original')
    if default_channels == 'stereo' and all(t.get('channels', 0) <= 2 for t in title['audio'] if t['id'] in audio):
        default_channels = 'original'
    c['channels'] = c.get('channels') or default_channels
    if c['channels'] not in ('original', 'stereo'):
        raise BackendError('Select original channels or stereo.')
    if audio_codec == 'copy' and c['channels'] != 'original':
        raise BackendError('Changing channel count requires AAC or AC-3 encoding.')
    resolution = str(c.get('resolution', 'original'))
    if resolution not in {str(r['id']) for r in title['resolutions']}:
        raise BackendError('Selected resolution is unavailable for this title.')
    if profile['video_codec'] == 'copy' and resolution != 'original':
        raise BackendError('Original-quality copy cannot resize the video.')
    c['resolution'] = resolution
    if profile['video_codec'] != 'copy':
        try:
            quality = int(c.get('quality', profile.get('default_quality', 20)))
        except (ValueError, TypeError) as exc:
            raise BackendError('Invalid quality setting.') from exc
        if quality not in {int(q['id']) for q in profile['quality_values']}:
            raise BackendError('Quality is outside the available values.')
        c['quality'] = quality
        c['preset'] = c.get('preset', profile.get('default_preset', 'medium'))
        if c['preset'] not in {p['id'] for p in profile['presets']}:
            raise BackendError('Selected encoder speed is unavailable.')
    else:
        c['quality'] = None
        c['preset'] = None
    output = Path(c.get('output') or '').expanduser()
    if not c.get('output'):
        raise BackendError('Choose an output movie filename.')
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise BackendError('Output already exists. Choose a new filename; existing files are never overwritten.')
    if output.suffix.lower() != f'.{profile['extension']}':
        raise BackendError(f'This profile needs a .{profile['extension']} output filename.')
    if not output.parent.is_dir() or not os.access(output.parent, os.W_OK):
        raise BackendError('Output folder is missing or is not writable.')
    c['output'] = str(output)
    return c


def track_spec(track_id):
    if track_id.startswith('stream:'):
        return '0:' + track_id.split(':', 1)[1]
    return '0:i:' + track_id


def build_ffmpeg_command(config: dict, title: dict, input_path: str, output_path: str) -> list[str]:
    c = config
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-n', '-loglevel', 'warning', '-fflags', '+genpts']
    if c.get('source_type') == 'file':
        start = title['chapters'][c['chapter_start'] - 1]['start']
        end_ch = title['chapters'][c['chapter_end'] - 1]
        cmd += ['-ss', str(start), '-i', input_path, '-t', str(end_ch['start'] + end_ch['duration'] - start)]
    else:
        cmd += ['-probesize', '64000000', '-analyzeduration', '120000000', '-i', input_path]
    video = '0:' + str(title['video_stream']) if c.get('source_type') == 'file' else '0:v:0'
    cmd += ['-map', video]
    ordered = [c['default_audio']] + [a for a in c['audio'] if a != c['default_audio']]
    for a in ordered:
        cmd += ['-map', track_spec(a)]
    for s in c.get('subtitles', []):
        cmd += ['-map', track_spec(s)]
    if c['profile'] in ('original-mkv', 'stereo-mkv'):
        cmd += ['-c:v', 'copy']
    else:
        filters = []
        if c.get('source_type') != 'file':
            filters.append('bwdif=mode=send_frame:parity=auto:deint=interlaced')
        if c['resolution'] != 'original':
            filters.append(f'scale={int(c['resolution'])}:-2')
        if filters:
            cmd += ['-vf', ','.join(filters)]
        cmd += ['-c:v', 'libx264', '-crf', str(c['quality']), '-preset', c['preset'], '-pix_fmt', 'yuv420p']
    cmd += ['-c:a', c['audio_codec']]
    if c['audio_codec'] != 'copy':
        if c['channels'] == 'stereo':
            cmd += ['-ac', '2']
        cmd += [
            '-b:a',
            '192k' if c['audio_codec'] == 'aac' and c['channels'] == 'stereo' else '384k' if c['audio_codec'] == 'aac' else '448k',
        ]
        cmd += ['-af', 'aresample=async=1:first_pts=0']
    if c.get('subtitles'):
        cmd += ['-c:s', 'copy']
    for i, ident in enumerate(ordered):
        track = next((a for a in title['audio'] if a['id'] == ident))
        code = {
            'en': 'eng',
            'fr': 'fre',
            'es': 'spa',
            'de': 'ger',
            'it': 'ita',
            'ja': 'jpn',
            'zh': 'chi',
            'pt': 'por',
            'nl': 'dut',
            'ko': 'kor',
            'ru': 'rus',
        }.get(track.get('language_code'), track.get('language_code') or 'und')
        label = f'{track['language']} · {track['description']} · source {ident}'
        cmd += [
            f'-metadata:s:a:{i}',
            f'language={code}',
            f'-metadata:s:a:{i}',
            f'title={label}',
            f'-disposition:a:{i}',
            'default' if i == 0 else '0',
        ]
    for i, ident in enumerate(c.get('subtitles', [])):
        track = next((s for s in title['subtitles'] if s['id'] == ident))
        code = {'en': 'eng', 'fr': 'fre', 'es': 'spa'}.get(track.get('language_code'), track.get('language_code') or 'und')
        cmd += [f'-metadata:s:s:{i}', f'language={code}', f'-disposition:s:{i}', '0']
    cmd += ['-avoid_negative_ts', 'make_zero', '-max_muxing_queue_size', '4096']
    if c['profile'].endswith('mp4'):
        cmd += ['-movflags', '+faststart', '-f', 'mp4']
    else:
        cmd += ['-f', 'matroska']
    cmd += ['-progress', 'pipe:1', '-stats_period', '0.5', output_path]
    return cmd


def run_ffmpeg(command, duration, progress):
    global CHILD
    cancelled()
    with tempfile.TemporaryFile(mode='w+t') as errors:
        try:
            CHILD = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True, start_new_session=True)
            for line in CHILD.stdout:
                cancelled()
                key, _, value = line.strip().partition('=')
                if key == 'out_time_us':
                    try:
                        progress(35 + min(1, float(value) / 1000000.0 / max(duration, 0.001)) * 63, 'Creating movie')
                    except ValueError:
                        pass
            status = CHILD.wait()
            cancelled()
            errors.seek(0)
            diagnostics = errors.read()[-6000:]
            if status:
                raise BackendError('FFmpeg could not create the movie. ' + diagnostics)
            if diagnostics:
                emit('log', message=diagnostics)
        finally:
            if CHILD is not None:
                if CHILD.poll() is None:
                    CHILD.terminate()
                    try:
                        CHILD.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        CHILD.kill()
                        CHILD.wait()
                if CHILD.stdout:
                    CHILD.stdout.close()
                CHILD = None


def selected_cells(title, c):
    chapters = title['chapters'][c['chapter_start'] - 1:c['chapter_end']]
    first, last = (chapters[0]['first_cell'], chapters[-1]['last_cell'])
    return [cell for cell in title['cells'] if first <= cell['number'] <= last]


def publish_output(partial: Path, output: Path):
    """Atomic Linux no-replace publication, including NTFS/exFAT/FAT USB drives.

    Work and output share a parent filesystem. Unlike hard links this does not
    require Unix filesystem features. A destination created mid-job is preserved.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, 'renameat2', None)
    if rename is None:
        raise BackendError('This system lacks atomic no-overwrite publication (renameat2). No existing file was changed.')
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(partial), -100, os.fsencode(output), 1):
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            raise BackendError('Output appeared during export. It was preserved; choose a different filename.')
        raise BackendError(f'Cannot publish movie without overwriting another file: {os.strerror(error)}')


def preview_directory():
    """Publish listening clips where external players can see them.

    Snap players have private /tmp directories and usually cannot read hidden
    home caches. Keep completed previews in a visible Videos subfolder; only
    extraction scratch data belongs in the private temporary work directory.
    """
    home = Path.home().resolve()
    videos = home / 'Videos'
    if shutil.which('xdg-user-dir'):
        try:
            configured = Path(checked_run(['xdg-user-dir', 'VIDEOS'], timeout=5).strip())
            if configured.is_absolute():
                relative = configured.resolve().relative_to(home)
                if not any(part.startswith('.') for part in relative.parts):
                    videos = configured
        except (BackendError, ValueError):
            pass
    directory = videos / 'Disc Studio Previews'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def create_movie(config, preview=False, dry_run=False):
    scan = scan_source(config['source'])
    caps = capabilities()
    if preview:
        title = _select_title(config, scan)
        ident = config.get('preview_audio') or config.get('default_audio')
        if ident not in {a['id'] for a in title['audio']}:
            raise BackendError('Choose an available audio track to preview.')
        if not caps['preview_available']:
            raise BackendError('Audio preview needs installed H.264 and AAC encoders.')
        preview_dir = preview_directory()
        config = {
            **config,
            'audio': [ident],
            'default_audio': ident,
            'subtitles': [],
            'profile': 'h264-mp4',
            'audio_codec': 'aac',
            'channels': 'stereo',
            'resolution': 'original',
            'quality': 23,
            'preset': 'veryfast',
            'output': str(preview_dir / f'preview-{uuid.uuid4().hex}.mp4'),
        }
    c = validate_config(config, scan, caps)
    title = _select_title(c, scan)
    output = Path(c['output'])
    temp_parent = output.parent
    cells = selected_cells(title, c) if scan['source_type'] == 'dvd' else []
    raw_size = sum((x['last_sector'] - x['first_sector'] + 1 for x in cells)) * SECTOR
    needed = raw_size * 2 + 64 * 1024 ** 2 if raw_size else min(Path(scan['source']).stat().st_size * 2 + 64 * 1024 ** 2, 20 * 1024 ** 3)
    if preview:
        needed = 128 * 1024 ** 2
    if shutil.disk_usage(temp_parent).free < needed:
        raise BackendError(f'Not enough free space in {temp_parent}. Need approximately {needed / 1024 ** 3:.1f} GiB including temporary data.')
    if dry_run:
        return {
            'config': c,
            'title': title['name'],
            'required_bytes': needed,
            'audio': [a for a in title['audio'] if a['id'] in c['audio']],
        }

    def progress(percent, message):
        emit('progress', percent=round(percent, 1), phase='read' if message.startswith('Reading') else 'encode', message=message)
    emit('progress', percent=0, phase='scan', message='Source validated. Reading selected title.')
    with tempfile.TemporaryDirectory(prefix='.disc-studio-', dir=temp_parent) as work:
        work = Path(work)
        raw = work / 'title.vob'
        partial = work / f'movie.{output.suffix.lstrip('.')}'
        duration = sum((ch['duration'] for ch in title['chapters'][c['chapter_start'] - 1:c['chapter_end']]))
        if scan['source_type'] == 'dvd':
            if preview:
                target = max(0.0, float(config.get('preview_start', 60)))
                elapsed = 0
                selected = None
                for cell in cells:
                    if elapsed + cell['duration'] > target:
                        selected = cell
                        break
                    elapsed += cell['duration']
                selected = selected or cells[0]
                size = selected['last_sector'] - selected['first_sector'] + 1
                skip = int(size * min(0.8, max(0, (target - elapsed) / max(selected['duration'], 1))))
                first = selected['first_sector'] + skip
                limit = min(selected['last_sector'], first + 16384)
                cells = [{**selected, 'first_sector': first, 'last_sector': limit}]
            with DVDReader(scan['source']) as dvd:

                def dvd_progress(percent, message):
                    ctypes.CDLL(None).fflush(None)
                    os.dup2(dvd.saved_stdout, 1)
                    try:
                        progress(percent, message)
                    finally:
                        os.dup2(2, 1)
                dvd.extract(title['vts'], cells, raw, dvd_progress)
            input_path = str(raw)
        else:
            input_path = scan['source']
        cmd = build_ffmpeg_command(c, title, input_path, str(partial))
        if preview and scan['source_type'] == 'file':
            position = max(0.0, float(config.get('preview_start', 60)))
            if not math.isfinite(position) or position >= title['duration']:
                raise BackendError('Preview position is outside this movie.')
            cmd[cmd.index('-ss') + 1] = str(position)
        if preview:
            if '-t' in cmd:
                cmd[cmd.index('-t') + 1] = '20'
            else:
                index = cmd.index('-map')
                cmd[index:index] = ['-t', '20']
            duration = 20
        emit('log', message='Audio mapping: ' + ', '.join((f'{a['language']} ({a['id']})' + (' [default]' if a['id'] == c['default_audio'] else '') for a in title['audio'] if a['id'] in c['audio'])))
        run_ffmpeg(cmd, duration, progress)
        emit('progress', percent=99, phase='verify', message='Checking movie streams and selected audio')
        result = probe_file(partial)
        streams = result.get('streams', [])
        aud = [s for s in streams if s['codec_type'] == 'audio']
        vid = [s for s in streams if s['codec_type'] == 'video']
        if len(aud) != len(c['audio']) or not vid or (not partial.stat().st_size):
            raise BackendError('Output verification failed: expected video/audio streams are missing.')
        actual = float(result.get('format', {}).get('duration', 0))
        if actual <= 0 or (not preview and abs(actual - duration) > max(5.0, duration * 0.01)):
            raise BackendError(f'Output duration {actual:.1f}s differs from selected title {duration:.1f}s. No final movie was published.')
        cancelled()
        publish_output(partial, output)
    emit('progress', percent=100, phase='complete', message='Movie ready')
    return {
        'output': str(output),
        'duration': actual,
        'message': 'Audio preview ready' if preview else 'Movie created and stream-checked. Original files were preserved.',
    }


def doctor():
    caps = capabilities()
    missing = [name for name in ('ffmpeg', 'ffprobe', 'libdvdread', 'libdvdcss') if not caps['tools'][name]]
    return {
        **caps,
        'missing': missing,
        'ready': not missing,
        'setup_command': 'sudo apt-get install ffmpeg libdvd-pkg python3-pyqt5 && sudo dpkg-reconfigure libdvd-pkg',
        'notes': [
            'Setup is explicit; scanning and ripping never run sudo or change system packages.',
            'For unlabeled audio, use Preview audio and select the track deliberately.',
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description='Disc Studio — inspect DVD metadata and create a movie with explicitly selected audio.')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('devices', 'capabilities', 'doctor'):
        p = sub.add_parser(name)
        p.add_argument('--json', action='store_true')
    p = sub.add_parser('scan', help='List actual titles, chapters, languages and stream IDs')
    p.add_argument('source')
    p.add_argument('--json', action='store_true')
    for name in ('run', 'preview'):
        p = sub.add_parser(name, help='Export a movie' if name == 'run' else 'Create a 20-second listening preview')
        p.add_argument('--config', help='JSON configuration file shared with the Qt frontend')
        p.add_argument('--source')
        p.add_argument('--title', type=int)
        p.add_argument('--audio', action='append', help='Stable stream ID from scan; repeat to include more than one')
        p.add_argument('--default-audio')
        p.add_argument('--subtitles', action='append')
        p.add_argument('--profile')
        p.add_argument('--output')
        p.add_argument('--chapter-start', type=int)
        p.add_argument('--chapter-end', type=int)
        p.add_argument('--quality', type=int)
        p.add_argument('--preset')
        p.add_argument('--audio-codec')
        p.add_argument('--channels')
        p.add_argument('--resolution')
        p.add_argument('--preview-audio')
        p.add_argument('--preview-start', type=float)
        p.add_argument('--dry-run', action='store_true')
        p.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, handle_cancel)
    signal.signal(signal.SIGINT, handle_cancel)
    try:
        if args.command in ('devices', 'capabilities', 'doctor'):
            result = {'devices': devices, 'capabilities': capabilities, 'doctor': doctor}[args.command]()
        elif args.command == 'scan':
            result = scan_source(args.source)
        else:
            config = {}
            if args.config:
                with open(args.config, encoding='utf-8') as file:
                    config = json.load(file)
                if not isinstance(config, dict):
                    raise BackendError('Configuration must be a JSON object.')
            for key, value in vars(args).items():
                if key not in ('command', 'config', 'dry_run', 'json') and value is not None:
                    config[key] = value
            if not config.get('source'):
                raise BackendError('Choose a source with --source or --config.')
            result = create_movie(config, preview=args.command == 'preview', dry_run=args.dry_run)
            if not args.dry_run:
                emit('complete', **result)
                return 0
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        return 0
    except Cancelled as exc:
        emit('cancelled', message=str(exc))
        return 130
    except (BackendError, OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        emit('error', message=str(exc))
        return 1


if __name__ == '__main__':
    sys.exit(main())
