"""Project board: print projects, each split into plates that move through stages."""

import uuid
from flask import abort, jsonify, request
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


def register_projects(app, db, data, library, model, now):
    # data and library are the roots a file must live under before it is opened (print-time reads).
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,color TEXT NOT NULL,position INTEGER NOT NULL,archived INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        ''')

    def reorder(items, id, position):
        """Return ids in their new order after moving id to position (clamped)."""
        rest = [i for i in items if i != id]
        rest.insert(min(position, len(rest)), id)
        return rest

    @app.get('/api/projects')
    def list_projects():
        archived = request.args.get('archived') == '1'
        with db() as c:
            where = '' if archived else 'WHERE archived=0'
            projects = [dict(r) for r in c.execute('SELECT * FROM projects ' + where + ' ORDER BY position,created_at')]
        for p in projects:
            p['archived'] = bool(p['archived'])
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
