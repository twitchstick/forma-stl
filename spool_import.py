"""Read the spool list that 3D Filament Profiles (3dfilamentprofiles.com) exports as a CSV file."""

import csv
import io
import re

SOURCE = 'spooldb:'  # in front of the site's own spool code, so a second import skips what is already here
NEEDED = {'short_code', 'material', 'color', 'remaining_grams'}
MAX_CHARS = 2_000_000
MAX_SPOOLS = 5000
FULL_GRAMS = 1000  # the export does not say how much a full spool holds
CODE = re.compile(r'^(.*\S)\s*\((\d{4,6})\)$')  # Bambu Lab's color number, as in "Black (10101)"
HEX = re.compile(r'#[0-9A-Fa-f]{6}')


def cell(row, key):
    value = (row.get(key) or '').strip()
    # The site puts a ' in front of text that a spreadsheet could take for a formula.
    return value[1:].strip() if re.match(r"'[=+\-@]", value) else value


def read_spool(row):
    """One line of the export as the details of a spool, plus 'left_grams', 'used_up' and 'ref'."""
    code, color, kind = cell(row, 'short_code'), cell(row, 'color'), cell(row, 'material_type')
    if not code:
        raise ValueError('It has no spool code.')
    try:
        left = float(cell(row, 'remaining_grams'))
    except ValueError:
        raise ValueError('It does not say how much is left.') from None
    numbered = CODE.match(color)
    if numbered:
        color = numbered[1]
    if kind.strip('- ').lower() == 'other':
        kind = ''
    place = cell(row, 'location')
    notes = [
        cell(row, 'notes'),
        numbered and f'Color number {numbered[2]}',
        place.lower() not in ('', 'shelf', 'empty') and f'Location: {place}',
    ]
    shade = HEX.search(cell(row, 'rgb'))  # A two-colored spool lists both; the first one stands for it.
    return {
        'brand': cell(row, 'brand'),
        'material': cell(row, 'material'),
        'name': f'{kind} {color}'.strip(),
        'color': shade[0] if shade else '',
        'net_grams': max(FULL_GRAMS, left) if left == left else left,
        'notes': '\n'.join(n for n in notes if n),
        'left_grams': left,
        'used_up': left == 0 or place.lower() == 'empty',
        'ref': SOURCE + code,
    }


def read_export(text):
    """[(line number, spool or None, what is wrong with the line or '')] for a whole file."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Choose the CSV file you exported.')
    if len(text) > MAX_CHARS:
        raise ValueError('This file is too large to be a list of spools.')
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff'), newline=''))
    result = []
    try:
        if not NEEDED <= {(name or '').strip() for name in reader.fieldnames or []}:
            raise ValueError(
                'This is not a spool list from 3D Filament Profiles. On that site, open My Spools and choose '
                'Export My Spools (CSV).'
            )
        reader.fieldnames = [(name or '').strip() for name in reader.fieldnames]
        for row in reader:
            if len(result) == MAX_SPOOLS:
                raise ValueError(f'Forma can import up to {MAX_SPOOLS} spools from one file.')
            try:
                result.append((reader.line_num, read_spool(row), ''))
            except ValueError as error:
                result.append((reader.line_num, None, str(error)))
    except csv.Error:
        raise ValueError('This file could not be read as CSV.') from None
    return result
