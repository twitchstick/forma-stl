"""The build plates inside a Bambu Studio or Orca 3MF: number, name, picture and print time.

Reads only the slicer's small settings files and one picture at a time, never the meshes.
Every read is bounded, because the sizes a ZIP file claims can lie.
"""

import hashlib
import math
import os
import re
import zipfile
from xml.etree import ElementTree

MAX_MINUTES = 20000
MAX_ZIP_ENTRIES = 5000  # The same entry bound model analysis uses.
MAX_FILE_PLATES = 200
MAX_FILAMENTS = 32
MAX_FILAMENT_GRAMS = 20_000
SLICE_INFO = 'metadata/slice_info.config'
MAX_SLICE_INFO = 2 * 1024 * 1024
MODEL_SETTINGS = 'metadata/model_settings.config'
MAX_MODEL_SETTINGS = 8 * 1024 * 1024
MAX_PICTURE = 10 * 1024 * 1024
PICTURE = re.compile(r'^metadata/plate_(\d{1,3})\.png$')
UNREADABLE = (
    OSError,
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    ElementTree.ParseError,
    ValueError,
    RuntimeError,
    EOFError,
    NotImplementedError,
)


def entries_of(z):
    entries = z.infolist()
    if len(entries) > MAX_ZIP_ENTRIES:
        raise ValueError('Too many files.')
    return {i.filename.lower(): i for i in entries}


def read_entry(z, info, limit):
    if info.file_size > limit:
        raise ValueError('Too large.')
    with z.open(info) as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError('Too large.')
    return body


def read_config(z, info, limit):
    body = read_entry(z, info, limit)
    if b'<!DOCTYPE' in body or b'<!ENTITY' in body:
        raise ValueError('Unexpected content.')
    return ElementTree.fromstring(body)


def metadata(element):
    return {m.get('key'): m.get('value') for m in element.findall('metadata')}


def slice_times(root):
    plates = []
    for n, plate in enumerate(root.iter('plate'), 1):
        meta = metadata(plate)
        try:
            index = int(meta.get('index') or n)
            seconds = float(meta.get('prediction') or 0)
        except ValueError:
            continue
        if not math.isfinite(seconds) or seconds <= 0:
            continue
        minutes = math.ceil(seconds / 60)
        if minutes <= MAX_MINUTES:
            plates.append({'index': index, 'minutes': minutes})
    return plates


def slice_filaments(root):
    """{plate number: [{material, color, grams}]} for the plates that were sliced."""
    plates = {}
    for n, plate in enumerate(root.iter('plate'), 1):
        found = []
        try:
            index = int(metadata(plate).get('index') or n)
            for f in plate.findall('filament')[:MAX_FILAMENTS]:
                grams = float(f.get('used_g') or 0)
                if math.isfinite(grams) and 0 < grams <= MAX_FILAMENT_GRAMS:
                    color = str(f.get('color') or '')[:7].upper()
                    found.append({'material': str(f.get('type') or '')[:40], 'color': color, 'grams': grams})
        except ValueError:
            continue
        plates[index] = found
    return plates


def slice_plates(path):
    """Plates with a print time as [{index, minutes}], or [] when unsliced or unreadable."""
    try:
        with zipfile.ZipFile(path) as z:
            info = entries_of(z).get(SLICE_INFO)
            return slice_times(read_config(z, info, MAX_SLICE_INFO)) if info else []
    except UNREADABLE:
        return []


def object_name(value):
    return re.sub(r'\.(stl|obj|step|stp|3mf)$', '', ' '.join(str(value or '').split()), flags=re.I)


def named_plates(root):
    """{number: (title, first part)} for every plate that has something on it."""
    names = {o.get('id'): object_name(metadata(o).get('name')) for o in root.findall('object')}
    order = list(names)
    plates = {}
    for n, plate in enumerate(root.findall('plate'), 1):
        meta = metadata(plate)
        try:
            number = int(meta.get('plater_id') or n)
        except ValueError:
            continue
        parts = [metadata(i).get('object_id') for i in plate.findall('model_instance')]
        if not parts or not 1 <= number <= 999:
            continue  # An empty plate has nothing to print.
        # The name given in the slicer, or the part's own name when it is alone on the plate.
        name = ' '.join((meta.get('plater_name') or '').split())
        if not name and len(set(parts)) == 1:
            name = names.get(parts[0], '')
        # Orca names a plate's G-code after the part that comes first in the project.
        first = min((p for p in parts if p in names), key=order.index, default=None)
        plates[number] = (f'Plate {number}' + (f' – {name}' if name else ''), names.get(first, '')[:200])
    return plates


def file_plates(path):
    """Every plate in a 3MF as [{index, title, part, minutes, filaments, picture}], in order. [] when there are none."""
    try:
        with zipfile.ZipFile(path) as z:
            entries = entries_of(z)
            pictures = {int(m[1]) for m in map(PICTURE.match, entries) if m}
            titles, times, filaments = {}, {}, {}
            if MODEL_SETTINGS in entries:
                try:
                    titles = named_plates(read_config(z, entries[MODEL_SETTINGS], MAX_MODEL_SETTINGS))
                except UNREADABLE:
                    pass  # The other two sources may still know the plates.
            if SLICE_INFO in entries:
                try:
                    root = read_config(z, entries[SLICE_INFO], MAX_SLICE_INFO)
                    times = {p['index']: p['minutes'] for p in slice_times(root)}
                    filaments = slice_filaments(root)
                except UNREADABLE:
                    pass
    except UNREADABLE:
        return []
    numbers = sorted(n for n in (titles or times or pictures) if 1 <= n <= 999)[:MAX_FILE_PLATES]
    return [
        {
            'index': n,
            'title': titles[n][0][:200] if n in titles else f'Plate {n}',
            'part': titles[n][1] if n in titles else '',
            'minutes': times.get(n),
            'filaments': filaments.get(n, []),
            'picture': n in pictures,
        }
        for n in numbers
    ]


def plate_picture(path, number, cache):
    """A cached PNG of one plate, or None."""
    from previews import normalize_image

    stat = path.stat()
    key = hashlib.sha256(f'plate-v2:{number}:{path}:{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest()
    target = cache / (key + '.png')
    if target.exists():
        return target
    try:
        with zipfile.ZipFile(path) as z:
            info = entries_of(z).get(f'metadata/plate_{number}.png')
            if not info:
                return None
            body = normalize_image(read_entry(z, info, MAX_PICTURE))
    except UNREADABLE:
        return None
    cache.mkdir(exist_ok=True)
    partial = target.with_suffix(f'.{os.getpid()}-{os.urandom(4).hex()}.tmp')
    partial.write_bytes(body)
    os.replace(partial, target)
    return target
