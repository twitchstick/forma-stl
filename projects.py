"""Project board: print projects, each split into plates that move through stages."""

import math
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from flask import abort, jsonify, request, send_from_directory
from catalog_tools import text

STAGES = ('Backlog', 'Ready', 'Queued', 'Printing', 'Done', 'Failed')
# Label colors only. A fixed palette keeps every label readable on light and dark backgrounds.
PROJECT_COLORS = (
    '#d9583b',  # Red
    '#e09a2c',  # Amber
    '#b4a22a',  # Olive
    '#4f9d5d',  # Green
    '#2f9e94',  # Teal
    '#3d86c9',  # Blue
    '#6a6fd1',  # Indigo
    '#9c62c4',  # Purple
    '#cf5a94',  # Pink
    '#8a7d70',  # Stone
)
MAX_PROJECTS = 500
MAX_PLATES = 1000  # per project
MAX_MINUTES = 20000
# Print-time reads only the slicer's small summary file, never the meshes.
SLICE_INFO = 'metadata/slice_info.config'
MAX_SLICE_INFO = 2 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000  # The same entry bound model analysis uses.


def flag(value):
    if not isinstance(value, bool):
        raise ValueError('Use true or false.')
    return int(value)


def position_value(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('Use a position of 0 or more.')
    return value


def project_name(value):
    name = text(value if value is not None else '', 1000)
    if not name:
        raise ValueError('Name your project.')
    if len(name) > 100:
        raise ValueError('Use a project name of at most 100 characters.')
    return name


def project_color(value):
    color = value.lower() if isinstance(value, str) else value
    if color not in PROJECT_COLORS:
        raise ValueError('Choose one of the project colors.')
    return color


def plate_title(value):
    title = text(value if value is not None else '', 1000)
    if not title:
        raise ValueError('Name this plate.')
    if len(title) > 200:
        raise ValueError('Use a plate title of at most 200 characters.')
    return title


def stage_value(value):
    if value not in STAGES:
        raise ValueError('Choose a board column: ' + ', '.join(STAGES) + '.')
    return value


def minutes_value(value):
    if value in ('', None):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_MINUTES:
        raise ValueError('Use a print time from 1 minute to ' + str(MAX_MINUTES) + ' minutes.')
    return value


def reference(value):
    if value in ('', None):
        return None
    if not isinstance(value, str):
        raise ValueError('Use text for this field.')
    return value.strip()[:100] or None


def slice_plates(path):
    """Plates in a Bambu Studio / Orca sliced 3MF as [{index, minutes}], or [] when unsliced or unreadable."""
    try:
        with zipfile.ZipFile(path) as z:
            entries = z.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                return []
            info = next((i for i in entries if i.filename.lower() == SLICE_INFO), None)
            if not info or info.file_size > MAX_SLICE_INFO:
                return []
            with z.open(info) as stream:
                # The stored size can lie; never decompress more than the bound.
                body = stream.read(MAX_SLICE_INFO + 1)
        if len(body) > MAX_SLICE_INFO or b'<!DOCTYPE' in body or b'<!ENTITY' in body:
            return []
        root = ElementTree.fromstring(body)
    except (
        OSError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        ElementTree.ParseError,
        ValueError,
        RuntimeError,
        EOFError,
    ):
        return []
    plates = []
    for n, plate in enumerate(root.iter('plate'), 1):
        meta = {m.get('key'): m.get('value') for m in plate.findall('metadata')}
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


def reorder(items, id, position):
    """Return ids in their new order after moving id to position (clamped)."""
    rest = [i for i in items if i != id]
    rest.insert(min(position, len(rest)), id)
    return rest


def group(c, project_id, stage, without=None):
    return [
        r[0]
        for r in c.execute(
            'SELECT id FROM plates WHERE project_id=? AND stage=? AND id IS NOT ? ORDER BY position,created_at',
            (project_id, stage, without),
        )
    ]


def renumber(c, ids):
    for n, pid in enumerate(ids):
        c.execute('UPDATE plates SET position=? WHERE id=?', (n, pid))


def move_plate(c, plate, stage, stamp):
    """Move a plate row to the end of another column, keeping both columns numbered."""
    c.execute('UPDATE plates SET stage=?,updated_at=? WHERE id=?', (stage, stamp, plate['id']))
    renumber(c, group(c, plate['project_id'], stage, plate['id']) + [plate['id']])
    renumber(c, group(c, plate['project_id'], plate['stage'], plate['id']))


def register_projects(app, db, data, library, model, now):
    # data and library are the roots a file must live under before it is opened (print-time reads).
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT NOT NULL,position INTEGER NOT NULL,archived INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS plates(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,title TEXT NOT NULL,model_id TEXT REFERENCES models(id) ON DELETE SET NULL,file_id TEXT REFERENCES files(id) ON DELETE SET NULL,printer_id TEXT REFERENCES printers(id) ON DELETE SET NULL,print_minutes INTEGER,stage TEXT NOT NULL,position INTEGER NOT NULL,notes TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS plates_board ON plates(project_id,stage,position);
        ''')

    @app.get('/projects')
    def projects_page():
        # The board is drawn in the browser; its address loads the app shell.
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/projects')
    def list_projects():
        archived = request.args.get('archived') == '1'
        with db() as c:
            where = '' if archived else 'WHERE archived=0'
            projects = [dict(r) for r in c.execute('SELECT * FROM projects ' + where + ' ORDER BY position,created_at')]
            plates = {}
            for r in c.execute(
                'SELECT pl.*,pr.name AS printer_name,m.title AS model_title,m.cover_id AS model_cover_id,f.name AS file_name '
                'FROM plates pl LEFT JOIN printers pr ON pl.printer_id=pr.id LEFT JOIN models m ON pl.model_id=m.id '
                'LEFT JOIN files f ON pl.file_id=f.id ORDER BY pl.position,pl.created_at'
            ):
                plates.setdefault(r['project_id'], []).append(dict(r))
        for p in projects:
            p['archived'] = bool(p['archived'])
            p['plates'] = plates.get(p['id'], [])
        return jsonify(projects)

    @app.post('/api/projects')
    def add_project():
        p = request.get_json()
        name = project_name(p.get('name'))
        color = project_color(p.get('color'))
        id = str(uuid.uuid4())
        with db() as c:
            if c.execute('SELECT count(*) FROM projects').fetchone()[0] >= MAX_PROJECTS:
                raise ValueError('Keep up to ' + str(MAX_PROJECTS) + ' projects.')
            position = c.execute('SELECT COALESCE(max(position)+1,0) FROM projects').fetchone()[0]
            c.execute('INSERT INTO projects VALUES (?,?,?,?,0,?,?)', (id, name, color, position, now(), now()))
        return jsonify(id=id), 201

    @app.patch('/api/projects/<id>')
    def edit_project(id):
        p = request.get_json()
        if not isinstance(p, dict):
            raise ValueError('Send the project changes as an object.')
        with db() as c:
            old = c.execute('SELECT * FROM projects WHERE id=?', (id,)).fetchone()
            if not old:
                abort(404, 'Project not found.')
            name = project_name(p['name']) if 'name' in p else old['name']
            color = project_color(p['color']) if 'color' in p else old['color']
            archived = flag(p['archived']) if 'archived' in p else old['archived']
            c.execute(
                'UPDATE projects SET name=?,color=?,archived=?,updated_at=? WHERE id=?',
                (name, color, archived, now(), id),
            )
            if 'position' in p:
                ids = [r[0] for r in c.execute('SELECT id FROM projects ORDER BY position,created_at')]
                for n, pid in enumerate(reorder(ids, id, position_value(p['position']))):
                    c.execute('UPDATE projects SET position=? WHERE id=?', (n, pid))
        return jsonify(ok=True)

    @app.delete('/api/projects/<id>')
    def remove_project(id):
        with db() as c:
            if not c.execute('DELETE FROM projects WHERE id=?', (id,)).rowcount:
                abort(404, 'Project not found.')
        return jsonify(ok=True)

    def plate_values(c, p, old=None):
        """Validate editable plate fields, merged over the stored plate when editing."""
        if not isinstance(p, dict):
            raise ValueError('Send the plate as an object.')
        old = old or {}
        title = plate_title(p['title']) if 'title' in p or not old else old['title']
        model_id = reference(p['model_id']) if 'model_id' in p else old.get('model_id')
        file_id = reference(p['file_id']) if 'file_id' in p else old.get('file_id')
        printer_id = reference(p['printer_id']) if 'printer_id' in p else old.get('printer_id')
        minutes = minutes_value(p['print_minutes']) if 'print_minutes' in p else old.get('print_minutes')
        notes = text(p['notes'], 5000) if 'notes' in p else old.get('notes', '')
        if model_id and not c.execute('SELECT id FROM models WHERE id=?', (model_id,)).fetchone():
            raise ValueError('Choose a model from your library.')
        if file_id:
            f = c.execute("SELECT model_id FROM files WHERE id=? AND kind='model'", (file_id,)).fetchone()
            if not f:
                raise ValueError('Choose a model file from your library.')
            if model_id and f[0] != model_id:
                if 'file_id' not in p:
                    file_id = None  # The model changed; the old file belonged to the previous one.
                else:
                    raise ValueError('Choose a file that belongs to the selected model.')
            elif not model_id:
                model_id = f[0]
        if printer_id and not c.execute('SELECT id FROM printers WHERE id=?', (printer_id,)).fetchone():
            raise ValueError('Choose one of your printers.')
        return {
            'title': title,
            'model_id': model_id,
            'file_id': file_id,
            'printer_id': printer_id,
            'print_minutes': minutes,
            'notes': notes,
        }

    def existing_project(c, id):
        if not c.execute('SELECT id FROM projects WHERE id=?', (id,)).fetchone():
            abort(404, 'Project not found.')

    @app.post('/api/projects/<id>/plates')
    def add_plate(id):
        p = request.get_json()
        with db() as c:
            existing_project(c, id)
            values = plate_values(c, p)
            stage = stage_value(p.get('stage', 'Backlog'))
            if c.execute('SELECT count(*) FROM plates WHERE project_id=?', (id,)).fetchone()[0] >= MAX_PLATES:
                raise ValueError('Keep up to ' + str(MAX_PLATES) + ' plates in one project.')
            plate_id = str(uuid.uuid4())
            ids = group(c, id, stage)
            c.execute(
                'INSERT INTO plates(id,project_id,title,model_id,file_id,printer_id,print_minutes,stage,position,notes,created_at,updated_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    plate_id,
                    id,
                    values['title'],
                    values['model_id'],
                    values['file_id'],
                    values['printer_id'],
                    values['print_minutes'],
                    stage,
                    len(ids),
                    values['notes'],
                    now(),
                    now(),
                ),
            )
            if 'position' in p:
                renumber(c, reorder(ids + [plate_id], plate_id, position_value(p['position'])))
        return jsonify(id=plate_id), 201

    @app.patch('/api/plates/<id>')
    def edit_plate(id):
        p = request.get_json()
        with db() as c:
            old = c.execute('SELECT * FROM plates WHERE id=?', (id,)).fetchone()
            if not old:
                abort(404, 'Plate not found.')
            values = plate_values(c, p, dict(old))
            project_id = reference(p['project_id']) if 'project_id' in p else old['project_id']
            if project_id != old['project_id']:
                if not project_id or not c.execute('SELECT id FROM projects WHERE id=?', (project_id,)).fetchone():
                    raise ValueError('Choose an existing project.')
            stage = stage_value(p['stage']) if 'stage' in p else old['stage']
            c.execute(
                'UPDATE plates SET title=?,model_id=?,file_id=?,printer_id=?,print_minutes=?,notes=?,project_id=?,stage=?,updated_at=? WHERE id=?',
                (*values.values(), project_id, stage, now(), id),
            )
            moved = (project_id, stage) != (old['project_id'], old['stage'])
            if moved or 'position' in p:
                # Renumber both the column it left and the one it joined, in this one transaction.
                target = group(c, project_id, stage, id)
                position = position_value(p['position']) if 'position' in p else len(target)
                renumber(c, reorder(target, id, position))
                if moved:
                    renumber(c, group(c, old['project_id'], old['stage'], id))
        return jsonify(ok=True)

    @app.delete('/api/plates/<id>')
    def remove_plate(id):
        with db() as c:
            old = c.execute('SELECT project_id,stage FROM plates WHERE id=?', (id,)).fetchone()
            if not old:
                abort(404, 'Plate not found.')
            c.execute('DELETE FROM plates WHERE id=?', (id,))
            renumber(c, group(c, old['project_id'], old['stage']))
        return jsonify(ok=True)

    @app.get('/api/files/<id>/print-time')
    def print_time(id):
        """Best-effort estimate from a sliced 3MF. Anything else is {minutes: null}, never an error."""
        with db() as c:
            f = c.execute("SELECT * FROM files WHERE id=? AND kind='model'", (id,)).fetchone()
        if not f:
            abort(404, 'File not found.')
        plates = []
        try:
            path = Path(f['path']).resolve()
            root = library if f['external'] else data / 'files'
            if path.suffix.lower() == '.3mf' and path.is_relative_to(root) and path.is_file():
                plates = slice_plates(path)
        except OSError:
            plates = []
        chosen = request.args.get('plate', '')
        pick = next((p for p in plates if str(p['index']) == chosen), plates[0] if plates else None)
        return jsonify(minutes=pick['minutes'] if pick else None, plate=pick['index'] if pick else None, plates=plates)
