"""Project board: print projects, each split into plates that move through stages."""

import uuid
from pathlib import Path
from flask import abort, jsonify, request, send_file, send_from_directory
from catalog_tools import text
from file_plates import MAX_MINUTES, file_plates, plate_picture, slice_plates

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
MAX_COPIES = 999  # of one plate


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


def plate_number(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 999:
        raise ValueError('Use a plate number from 1 to 999.')
    return value


def copies_value(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_COPIES:
        raise ValueError('Use a number of copies from 1 to ' + str(MAX_COPIES) + '.')
    return value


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


def printed_copies(plate):
    """Copies printed so far. In Done that is all of them, even if the owner ticked it early."""
    return plate['copies'] if plate['stage'] == 'Done' else min(plate['copies_done'], plate['copies'])


def set_printed(c, plate, done, stamp, otherwise=None):
    """Store how many copies are printed. All of them means Done; else it goes to otherwise, or stays."""
    done = max(0, min(done, plate['copies']))
    c.execute('UPDATE plates SET copies_done=?,updated_at=? WHERE id=?', (done, stamp, plate['id']))
    forget_counted(c, plate['id'], done)
    stage = otherwise or ('Ready' if plate['stage'] == 'Done' else plate['stage'])
    if done >= plate['copies']:
        stage = 'Done'
    if stage != plate['stage']:
        move_plate(c, plate, stage, stamp)


def forget_counted(c, plate_id, done):
    """Never more counted prints than printed copies, or correcting one later would subtract twice."""
    c.execute(
        'UPDATE print_jobs SET counted=0 WHERE id IN '
        '(SELECT id FROM print_jobs WHERE plate_id=? AND counted=1 ORDER BY started_at LIMIT -1 OFFSET ?)',
        (plate_id, done),
    )


def register_projects(app, db, data, library, model, now):
    # data and library are the roots a file must live under before it is opened (print-time reads).
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT NOT NULL,position INTEGER NOT NULL,archived INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS plates(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,title TEXT NOT NULL,model_id TEXT REFERENCES models(id) ON DELETE SET NULL,file_id TEXT REFERENCES files(id) ON DELETE SET NULL,printer_id TEXT REFERENCES printers(id) ON DELETE SET NULL,print_minutes INTEGER,stage TEXT NOT NULL,position INTEGER NOT NULL,notes TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS plates_board ON plates(project_id,stage,position);
        ''')

    known = {}  # file id -> ((size, mtime), plates): a board refresh must not touch the share again

    def disk_path(f):
        """The file on disk, or None when it is missing or outside the folders Forma may read."""
        try:
            path = Path(f['path']).resolve()
            root = library if f['external'] else data / 'files'
            return path if path.suffix.lower() == '.3mf' and path.is_relative_to(root) and path.is_file() else None
        except OSError:
            return None

    def plates_in(f):
        stamp = (f['size'], f['mtime_ns'], f['path'])
        saved = known.get(f['id'])
        if saved and saved[0] == stamp:
            return saved[1]
        path = disk_path(f)
        found = file_plates(path) if path else []
        if path:  # A share that is briefly away should be tried again.
            if len(known) > 2000:
                known.clear()
            known[f['id']] = (stamp, found)
        return found

    def first_part(c, plate):
        """The first part on a card's plate, which is what Orca names the file it sends.

        '' when another plate in the file starts with the same part: the name then fits both.
        """
        f = c.execute('SELECT * FROM files WHERE id=?', (plate['file_id'],)).fetchone()
        plates = plates_in(f) if f else []
        part = next((p['part'] for p in plates if p['index'] == plate['file_plate']), '')
        return part if [p['part'].lower() for p in plates].count(part.lower()) == 1 else ''

    app.extensions['plate_first_part'] = first_part

    def plate_source(c, plate):
        """The 3MF a card stands for: its own file, or its model's only 3MF."""
        if plate['file_id']:
            rows = c.execute('SELECT * FROM files WHERE id=?', (plate['file_id'],)).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM files WHERE model_id=? AND kind='model' AND lower(name) LIKE '%.3mf' LIMIT 2",
                (plate['model_id'],),
            ).fetchall()
        return dict(rows[0]) if len(rows) == 1 and rows[0]['name'].lower().endswith('.3mf') else None

    def plate_filaments(c, job):
        """What the slicer worked out for the plate a print was, or [] unless it is clear which file that is."""
        from print_history import plain_name

        plate = c.execute('SELECT * FROM plates WHERE id=?', (job['plate_id'],)).fetchone()
        number = job['plate_number'] or (plate['file_plate'] if plate else None)
        f = plate_source(c, plate) if plate else None
        if not f and job['model_id']:
            files = c.execute(
                "SELECT * FROM files WHERE model_id=? AND kind='model' AND lower(name) LIKE '%.3mf'", (job['model_id'],)
            ).fetchall()
            wanted = plain_name(job['name'], False)
            files = [r for r in files if plain_name(r['name'], False) == wanted] or files
            f = dict(files[0]) if len(files) == 1 else None
        plates = plates_in(f) if f else []
        if number is None and len(plates) == 1:
            number = plates[0]['index']
        return next((p['filaments'] for p in plates if p['index'] == number), [])

    app.extensions['plate_filaments'] = plate_filaments

    def model_file(id):
        with db() as c:
            f = c.execute("SELECT * FROM files WHERE id=? AND kind='model'", (id,)).fetchone()
        if not f:
            abort(404, 'File not found.')
        return dict(f)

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
                plates.setdefault(r['project_id'], []).append({**dict(r), 'live_percent': None, 'printed': None})
            by_id = {pl['id']: pl for group in plates.values() for pl in group}
            # What the printers reported about each plate; the newest print wins.
            for r in c.execute(
                "SELECT plate_id,state,percent,ended_at,printer_name FROM print_jobs WHERE plate_id IS NOT NULL AND state IN ('printing','paused','success') ORDER BY started_at"
            ):
                pl = by_id.get(r['plate_id'])
                if pl and r['state'] == 'success':
                    pl['printed'] = {'at': r['ended_at'], 'printer': r['printer_name']}
                elif pl:
                    pl['live_percent'] = r['percent'] or 0
            wanted = {p['id'] for p in projects}
            loose = [pl for id in wanted for pl in plates.get(id, []) if not pl['file_plate'] and pl['model_id']]
            sources = {pl['id']: plate_source(c, pl) for pl in loose}
        for pl in loose:
            # A card for a whole file that really holds several plates can be split into them.
            source = sources[pl['id']]
            pl['file_plates'] = len(plates_in(source)) if source else 0
            pl['source_file_id'] = source['id'] if source else None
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
        # A plate number belongs to its file; choosing another file drops it.
        number = plate_number(p['file_plate']) if 'file_plate' in p else old.get('file_plate')
        if not file_id or (old and 'file_plate' not in p and file_id != old.get('file_id')):
            number = None
        if printer_id and not c.execute('SELECT id FROM printers WHERE id=?', (printer_id,)).fetchone():
            raise ValueError('Choose one of your printers.')
        return {
            'title': title,
            'model_id': model_id,
            'file_id': file_id,
            'printer_id': printer_id,
            'print_minutes': minutes,
            'notes': notes,
            'file_plate': number,
            'copies': copies_value(p['copies']) if 'copies' in p else old.get('copies', 1),
        }

    def insert_plate(c, project_id, stage, values):
        id = str(uuid.uuid4())
        row = {
            'id': id,
            'project_id': project_id,
            **values,
            'stage': stage,
            'position': len(group(c, project_id, stage)),
            'created_at': now(),
            'updated_at': now(),
        }
        c.execute(
            'INSERT INTO plates(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')', tuple(row.values())
        )
        return id

    def room_for(c, project_id, count):
        if (
            c.execute('SELECT count(*) FROM plates WHERE project_id=?', (project_id,)).fetchone()[0] + count
            > MAX_PLATES
        ):
            raise ValueError('Keep up to ' + str(MAX_PLATES) + ' plates in one project.')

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
            room_for(c, id, 1)
            ids = group(c, id, stage)
            plate_id = insert_plate(c, id, stage, values)
            if 'position' in p:
                renumber(c, reorder(ids + [plate_id], plate_id, position_value(p['position'])))
        return jsonify(id=plate_id), 201

    @app.post('/api/projects/<id>/file-plates')
    def add_file_plates(id):
        """One card per plate of a 3MF. Plates of this file already in the project are left as they are."""
        p = request.get_json()
        if not isinstance(p, dict) or not isinstance(p.get('file_id'), str):
            raise ValueError('Choose a 3MF file.')
        f = model_file(p['file_id'])
        found = {pl['index']: pl for pl in plates_in(f)}
        copies = p.get('copies', {})  # {"2": 4}: plate 2 four times; any other plate once
        if not isinstance(copies, dict):
            raise ValueError('Send the copies as an object.')
        numbers = p.get('plates', list(found))
        if not isinstance(numbers, list) or not numbers or any(type(n) is not int or n not in found for n in numbers):
            raise ValueError('Choose plates that are in this file.')
        with db() as c:
            existing_project(c, id)
            stage = stage_value(p.get('stage', 'Ready'))
            seen = {}
            shared = {
                'file_id': f['id'],
                'model_id': f['model_id'],
                'printer_id': p.get('printer_id'),
                'notes': p.get('notes', ''),
            }
            if p.get('replace'):
                old = c.execute('SELECT * FROM plates WHERE id=? AND project_id=?', (p['replace'], id)).fetchone()
                if not old or old['model_id'] != f['model_id']:
                    raise ValueError('That card has changed. Reload and try again.')
                shared.update(printer_id=old['printer_id'], notes=old['notes'])
                copies = {str(n): old['copies'] for n in found}
                # One card cannot say which of its plates were printed, so only recorded prints count.
                stage = old['stage'] if old['stage'] in ('Backlog', 'Ready', 'Queued') else 'Ready'
                # Prints Forma recorded for the old card, by plate number.
                for r in c.execute(
                    'SELECT id,plate_number,state FROM print_jobs WHERE plate_id=? AND plate_number IS NOT NULL '
                    "AND state IN ('success','printing','paused') ORDER BY started_at DESC",
                    (old['id'],),
                ).fetchall():
                    seen.setdefault(r['plate_number'], []).append(dict(r))
                c.execute('DELETE FROM plates WHERE id=?', (old['id'],))
                renumber(c, group(c, id, old['stage']))
            have = {
                r[0] for r in c.execute('SELECT file_plate FROM plates WHERE project_id=? AND file_id=?', (id, f['id']))
            }
            new = [found[n] for n in sorted(set(numbers)) if n not in have]
            room_for(c, id, len(new))
            for pl in new:
                values = plate_values(
                    c,
                    {
                        **shared,
                        'title': pl['title'],
                        'print_minutes': pl['minutes'],
                        'file_plate': pl['index'],
                        'copies': copies.get(str(pl['index']), 1),
                    },
                )
                jobs = seen.get(pl['index'], [])
                printed = [j['id'] for j in jobs if j['state'] == 'success'][: values['copies']]
                where = 'Printing' if any(j['state'] != 'success' for j in jobs) else stage
                if len(printed) == values['copies']:
                    where = 'Done'
                plate_id = insert_plate(c, id, where, {**values, 'copies_done': len(printed)})
                for j in jobs:
                    c.execute(
                        'UPDATE print_jobs SET plate_id=?,counted=? WHERE id=?', (plate_id, j['id'] in printed, j['id'])
                    )
        return jsonify(added=len(new), skipped=len(set(numbers)) - len(new)), 201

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
            done = old['copies_done']
            if 'count' in p:  # One copy more or fewer, so two changes at once both count.
                if type(p['count']) is not int or p['count'] not in (1, -1):
                    raise ValueError('Count one copy at a time.')
                done = printed_copies(old) + p['count']
            elif values['copies'] != old['copies']:
                done = printed_copies(old)
            if stage == old['stage'] and ('count' in p or values['copies'] != old['copies']):
                if done >= values['copies']:
                    stage = 'Done'
                elif stage == 'Done':
                    stage = 'Ready'
            if stage != 'Done' and done >= values['copies']:
                done = 0  # Taken out of Done after every copy was printed: start over.
            done = max(0, min(done, values['copies']))
            c.execute(
                'UPDATE plates SET title=?,model_id=?,file_id=?,printer_id=?,print_minutes=?,notes=?,file_plate=?,copies=?,project_id=?,stage=?,copies_done=?,updated_at=? WHERE id=?',
                (*values.values(), project_id, stage, done, now(), id),
            )
            forget_counted(c, id, done)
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
        path = disk_path(model_file(id))
        plates = slice_plates(path) if path else []
        chosen = request.args.get('plate', '')
        pick = next((p for p in plates if str(p['index']) == chosen), plates[0] if plates else None)
        return jsonify(minutes=pick['minutes'] if pick else None, plate=pick['index'] if pick else None, plates=plates)

    @app.get('/api/files/<id>/plates')
    def list_file_plates(id):
        """The plates inside a 3MF. Any other file simply has none."""
        return jsonify(plates=plates_in(model_file(id)))

    @app.get('/api/files/<id>/plates/<int:number>/picture')
    def file_plate_picture(id, number):
        path = disk_path(model_file(id))
        picture = plate_picture(path, number, data / 'thumbnails') if path and 1 <= number <= 999 else None
        if not picture:
            abort(404, 'No picture of this plate.')
        return send_file(picture, mimetype='image/png', conditional=True)
