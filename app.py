"""Forma: a single-user, self-hosted print library."""

import gzip
import hashlib
import http.client
import ipaddress
import json
import os
import shutil
import socket
import ssl
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename
from previews import MESH_FORMATS, cached_mesh, cached_preview, tint
from library_services import LibraryServices
from makerworld_import import MakerWorldBridge
from catalog_tools import register_catalog_tools
from projects import register_projects
from printer_status import PrinterMonitor
from printers_live import register_printer_live
from alerts import register_alerts
from energy import register_energy
from print_history import PHOTO_FOLDER, register_print_history
from slicers import register_slicers
from spools import register_filament
from stats import register_stats
from account import Account
from source_import import SourceImports
from collection_schedule import CollectionSchedules
from source_metadata import parse_source, web_url
from migrations import add_columns, backup_before_upgrade, migrate

ROOT = Path(__file__).resolve().parent
MODELS = {'.stl', '.3mf', '.obj', '.step', '.stp', '.zip'}
IMAGES = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
DOCUMENTS = {'.pdf'}  # Assembly instructions and other guides that come with a model.


def file_kind(suffix):
    suffix = suffix.lower()
    return 'image' if suffix in IMAGES else 'document' if suffix in DOCUMENTS else 'model'


def is_pdf(path):
    # The PDF format allows a little leading junk before its marker.
    with open(path, 'rb') as stream:
        return b'%PDF-' in stream.read(1024)


def now():
    return datetime.now(timezone.utc).isoformat()


def public_url(url):
    p = urlsplit(url)
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.port not in (None, 80, 443):
        raise ValueError('Use a public http or https page URL.')
    addresses = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('Only public websites can be imported.')
    return url


def fetch_public(url, limit=3_000_000):
    # Resolve and pin the validated IP for each hop, including redirects. TLS
    # still verifies the original hostname. Never follow redirects into the LAN.
    for _ in range(6):
        public_url(url)
        p = urlsplit(url)
        port = p.port or (443 if p.scheme == 'https' else 80)
        addresses = socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)
        ip = addresses[0][4][0]
        if any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError('Only public websites can be imported.')
        conn = http.client.HTTPConnection(p.hostname, port, timeout=15)
        sock = socket.create_connection((ip, port), timeout=15)
        try:
            if p.scheme == 'https':
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
            conn.sock = sock
            target = p.path or '/'
            if p.query:
                target += '?' + p.query
            conn.request(
                'GET', target, headers={'User-Agent': 'Forma/1.0 personal-model-catalog', 'Accept-Encoding': 'identity'}
            )
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                location = r.getheader('Location')
                if not location:
                    raise ValueError('The page returned an invalid redirect.')
                url = urljoin(url, location)
                continue
            if r.status != 200:
                raise ValueError('The site did not allow this request.')
            body = r.read(limit + 1)
            if len(body) > limit:
                raise ValueError('The remote resource is too large.')
            return body, r.headers.get_content_type(), url
        finally:
            conn.close()
            sock.close()
    raise ValueError('Too many redirects.')


class MetadataParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta, self.title, self.in_title = {}, '', False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'meta':
            self.meta[(a.get('property') or a.get('name') or '').lower()] = a.get('content', '')
        if tag == 'title':
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data


def create_app(data_dir=None, library_dir=None, start_watcher=False):
    app = Flask(__name__, static_folder=str(ROOT / 'static'))
    data = Path(data_dir or os.environ.get('FORMA_DATA', '/data')).resolve()
    library = Path(library_dir or os.environ.get('FORMA_LIBRARY', '/library')).resolve()
    uploads = data / 'files'
    uploads.mkdir(parents=True, exist_ok=True)
    db_path = data / 'forma.sqlite3'
    backup_before_upgrade(db_path, log=lambda message: app.logger.warning(message))
    app.config.update(MAX_CONTENT_LENGTH=512 * 1024 * 1024)
    app.config['FORMA_LIBRARY_ROOT'] = str(library)

    @contextmanager
    def db():
        conn = sqlite3.connect(db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    with db() as c:
        c.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS models (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, creator TEXT NOT NULL DEFAULT '',
          source_url TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
          tags TEXT NOT NULL DEFAULT '[]', collection TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'Saved', favorite INTEGER NOT NULL DEFAULT 0,
          cover_id TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          import_key TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS files (
          id TEXT PRIMARY KEY, model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
          name TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL, kind TEXT NOT NULL,
          sha256 TEXT NOT NULL DEFAULT '', external INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS files_model_id ON files(model_id);
        ''')
        add_columns(
            c, 'models', {name: "TEXT NOT NULL DEFAULT ''" for name in ('license', 'license_url', 'attribution')}
        )
        add_columns(
            c, 'files', {name: 'INTEGER NOT NULL DEFAULT 0' for name in ('mtime_ns', 'hash_mtime_ns', 'hash_size')}
        )
        for row in c.execute('SELECT id,path,size FROM files WHERE mtime_ns=0').fetchall():
            try:
                path = Path(row['path']).resolve()
                if not (path.is_relative_to(library) or path.is_relative_to(uploads)):
                    continue
                stat = path.stat()
                if stat.st_size == row['size']:
                    c.execute('UPDATE files SET mtime_ns=? WHERE id=?', (stat.st_mtime_ns, row['id']))
            except OSError:
                pass

    account = Account(app, db, now)
    app.extensions['account'] = account

    @app.before_request
    def protect():
        if request.path.startswith('/api/companion/'):
            app.extensions['makerworld_bridge'].authorized_bridge_request()
            if request.method == 'OPTIONS':
                return ('', 204)
            return
        # A short-lived capability grants read-only access to one selected model file.
        # The download handler validates its token, expiry, path, and file fingerprint.
        if request.endpoint == 'slicer_download' and request.method in ('GET', 'HEAD'):
            return
        # Docker Manager downloads this non-sensitive logo without browser auth.
        if request.path == '/static/app-icon.png' and request.method in ('GET', 'HEAD'):
            return
        if request.path == '/health' and request.method in ('GET', 'HEAD'):
            return
        public_read = request.method in ('GET', 'HEAD') and request.path in (
            '/login',
            '/static/login.js',
            '/static/login.css',
            '/static/fonts/Barlow-400.woff2',
            '/static/fonts/Barlow-500.woff2',
            '/static/fonts/Barlow-600.woff2',
            '/static/fonts/ChakraPetch-700.woff2',
            '/static/manifest.webmanifest',
            '/static/icons/icon-192.png',
            '/static/icons/icon-512.png',
            '/static/icons/maskable-512.png',
            '/static/icons/apple-touch-icon.png',
        )
        public_auth = request.path in ('/api/auth/login', '/api/auth/status')
        if not public_read and request.path != '/api/auth/login':
            authenticated = account.authenticate()
            if not authenticated and not public_auth:
                if request.path in (
                    '/',
                    '/printers',
                    '/projects',
                    '/history',
                    '/filament',
                    '/filament/labels',
                    '/stats',
                ) or request.path.startswith(('/models/', '/printers/', '/s/')):
                    return send_from_directory(app.static_folder, 'login.html'), 401
                return jsonify(error='Sign in to Forma.', login_required=True), 401
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            origin = request.headers.get('Origin')
            if origin and urlsplit(origin).netloc != request.host:
                abort(403, 'Cross-origin changes are not allowed.')
            if request.headers.get('X-Forma-Request') != '1':
                abort(403, 'Missing request header.')

    @app.after_request
    def headers(response):
        response = account.cookies(response)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        if request.path.startswith('/api'):
            # Pictures and meshes can be reused until they change. The server is still
            # asked each time, so signing out or removing a file takes effect at once.
            reusable = request.endpoint in (
                'thumbnail',
                'get_file',
                'file_mesh',
                'file_plate_picture',
            ) and response.status_code in (200, 304)
            response.headers['Cache-Control'] = 'private, no-cache' if reusable else 'no-store'
        origin = request.headers.get('Origin', '')
        if request.path.startswith('/api/companion/') and origin.startswith(
            ('chrome-extension://', 'moz-extension://')
        ):
            response.headers['Access-Control-Allow-Origin'] = origin
            response.headers['Vary'] = 'Origin'
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
            response.headers['Access-Control-Allow-Headers'] = 'Authorization, Content-Type'
            response.headers['Access-Control-Max-Age'] = '300'
        return response

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error=exc.description), exc.code
        if isinstance(exc, KeyError):
            # A missing dict key names an internal field; log it, don't echo it.
            app.logger.info('Request missing field %r on %s', exc.args[0] if exc.args else '', request.path)
            return jsonify(error='Part of the request is missing. Reload the page and try again.'), 400
        if isinstance(exc, ValueError):
            # Validation messages in Forma are written for the person using it.
            return jsonify(error=str(exc)), 400
        app.logger.exception('Request failed')
        return jsonify(error='The request failed. Check server logs for details.'), 500

    def load_models(c, id=None):
        """Return catalog records, newest first, using one query per table rather than per model."""
        where, params = ('WHERE id=?', (id,)) if id else ('', ())
        records = [dict(r) for r in c.execute('SELECT * FROM models ' + where + ' ORDER BY created_at DESC', params)]
        if not records:
            return []
        scope, scope_params = ('WHERE model_id=?', (id,)) if id else ('', ())
        files, memberships, sources = {}, {}, {}
        for f in c.execute('SELECT model_id,id,name,size,kind FROM files ' + scope + ' ORDER BY rowid', scope_params):
            files.setdefault(f['model_id'], []).append({k: f[k] for k in ('id', 'name', 'size', 'kind')})
        for r in c.execute(
            'SELECT model_id,name FROM makerworld_memberships ' + scope + ' ORDER BY name', scope_params
        ):
            memberships.setdefault(r['model_id'], []).append(r['name'])
        source_where = (scope + ' AND' if scope else 'WHERE') + " remote_id NOT LIKE '%:%'"
        for r in c.execute(
            'SELECT model_id,remote_id,profile_id FROM makerworld_sources ' + source_where + ' ORDER BY rowid',
            scope_params,
        ):
            sources.setdefault(r['model_id'], {'remote_id': r['remote_id'], 'profile_id': r['profile_id']})
        for result in records:
            mid = result['id']
            result['tags'] = json.loads(result['tags'])
            result['favorite'] = bool(result['favorite'])
            result['files'] = files.get(mid, [])
            primary = [result['collection']] if result['collection'] else []
            result['collections'] = list(dict.fromkeys(primary + memberships.get(mid, [])))
            result['makerworld'] = sources.get(mid)
        return records

    def model(c, id):
        records = load_models(c, id)
        if not records:
            abort(404, 'Model not found.')
        return records[0]

    COLUMNS = (
        'title',
        'creator',
        'source_url',
        'description',
        'tags',
        'collection',
        'status',
        'favorite',
        'license',
        'license_url',
        'attribution',
    )

    def clean_model(payload):
        """Validate editable model fields and return them as stored in the models table."""
        title = str(payload.get('title', '')).strip()[:300]
        if not title:
            raise ValueError('Give this model a title.')
        tags = payload.get('tags', [])
        if not isinstance(tags, list) or len(tags) > 100:
            raise ValueError('Tags must be a list of up to 100 names.')
        tags = list(dict.fromkeys(str(t).strip()[:80] for t in tags if str(t).strip()))
        status = payload.get('status', 'Saved')
        if status not in ('Saved', 'To print', 'Printing', 'Printed'):
            raise ValueError('Invalid print status.')
        source = str(payload.get('source_url', '')).strip()[:3000]
        if source and (urlsplit(source).scheme not in ('http', 'https') or not urlsplit(source).hostname):
            raise ValueError('Source must be an http or https URL.')
        license_url = str(payload.get('license_url', '')).strip()
        if license_url and not web_url(license_url):
            raise ValueError('Use a public http or https license URL.')
        return {
            'title': title,
            'creator': str(payload.get('creator', ''))[:300],
            'source_url': source,
            'description': str(payload.get('description', ''))[:30000],
            'tags': json.dumps(tags),
            'collection': str(payload.get('collection', ''))[:100],
            'status': status,
            'favorite': int(bool(payload.get('favorite', False))),
            'license': str(payload.get('license', ''))[:500],
            'license_url': license_url,
            'attribution': str(payload.get('attribution', ''))[:2000],
        }

    def insert_model(c, payload, import_key=None):
        clean = clean_model(payload)
        id = str(uuid.uuid4())
        names = ('id', *COLUMNS, 'created_at', 'updated_at', 'import_key')
        c.execute(
            'INSERT INTO models (' + ','.join(names) + ') VALUES (' + ','.join('?' * len(names)) + ')',
            (id, *(clean[k] for k in COLUMNS), now(), now(), import_key),
        )
        return id

    @app.get('/')
    def home():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/models/<id>')
    def model_page(id):
        # Model pages are rendered in the browser; deep links load the same app shell.
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/health')
    def health():
        return jsonify(status='ok')

    @app.get('/api/models')
    def list_models():
        with db() as c:
            response = jsonify(load_models(c))
        # Descriptions shrink to about a quarter, which matters most on a phone.
        response.vary.add('Accept-Encoding')
        if 'gzip' in request.accept_encodings and response.content_length > 64_000:
            response.set_data(gzip.compress(response.get_data(), 1))
            response.headers['Content-Encoding'] = 'gzip'
        return response

    @app.post('/api/models')
    def add_model():
        with db() as c:
            payload = request.get_json()
            source = payload.get('source_url', '').strip()
            existing = c.execute('SELECT id FROM models WHERE source_url=?', (source,)).fetchone() if source else None
            if existing:
                return jsonify(error='This source is already in your library.', existing_id=existing[0]), 409
            id = insert_model(c, payload)
            return jsonify(model(c, id)), 201

    @app.post('/api/models/bulk')
    def bulk_update():
        payload = request.get_json()
        ids = payload.get('ids')
        changes = payload.get('changes', {})
        allowed = {'tags_add', 'tags_remove', 'collection', 'status', 'favorite'}
        if not isinstance(ids, list) or not ids or len(ids) > 1000 or not all(isinstance(id, str) for id in ids):
            raise ValueError('Select between 1 and 1000 models.')
        if not isinstance(changes, dict) or not changes or not set(changes) <= allowed:
            raise ValueError('Choose tags, a collection, status or a favorite state to update.')
        for name in ('tags_add', 'tags_remove'):
            tags = changes.get(name, [])
            if (
                not isinstance(tags, list)
                or len(tags) > 100
                or not all(isinstance(t, str) and len(t) <= 80 for t in tags)
            ):
                raise ValueError('Use up to 100 tags with at most 80 characters each.')
        if 'collection' in changes and (not isinstance(changes['collection'], str) or len(changes['collection']) > 100):
            raise ValueError('Collection names must be at most 100 characters.')
        if 'status' in changes and changes['status'] not in ('Saved', 'To print', 'Printing', 'Printed'):
            raise ValueError('Invalid print status.')
        if 'favorite' in changes and not isinstance(changes['favorite'], bool):
            raise ValueError('Favorite must be true or false.')
        with db() as c:
            for id in set(ids):
                old = model(c, id)
                tags = list(dict.fromkeys(old['tags'] + [t.strip() for t in changes.get('tags_add', []) if t.strip()]))
                remove = {t.strip() for t in changes.get('tags_remove', [])}
                tags = [t for t in tags if t not in remove]
                if len(tags) > 100:
                    raise ValueError('A model cannot have more than 100 tags.')
                if tags != old['tags']:
                    c.execute("INSERT OR IGNORE INTO source_locks VALUES (?,'tags')", (id,))
                c.execute(
                    'UPDATE models SET tags=?,collection=?,status=?,favorite=?,updated_at=? WHERE id=?',
                    (
                        json.dumps(tags),
                        changes.get('collection', old['collection']).strip(),
                        changes.get('status', old['status']),
                        int(changes.get('favorite', old['favorite'])),
                        now(),
                        id,
                    ),
                )
        return jsonify(updated=len(set(ids)))

    @app.patch('/api/models/<id>')
    def update_model(id):
        payload = request.get_json()
        with db() as c:
            old = model(c, id)
            merged = {**old, **{k: v for k, v in payload.items() if k in COLUMNS}}
            clean = clean_model(merged)
            app.extensions['source_imports'].mark_edits(c, id, old, clean)
            c.execute(
                'UPDATE models SET ' + ','.join(k + '=?' for k in COLUMNS) + ',updated_at=? WHERE id=?',
                (*(clean[k] for k in COLUMNS), now(), id),
            )
            if 'cover_id' in payload:
                cover = c.execute(
                    'SELECT id FROM files WHERE id=? AND model_id=? AND kind=?', (payload['cover_id'], id, 'image')
                ).fetchone()
                if not cover:
                    raise ValueError('Cover must be an attached image.')
                c.execute('UPDATE models SET cover_id=? WHERE id=?', (cover[0], id))
            return jsonify(model(c, id))

    @app.delete('/api/models/<id>')
    def delete_model(id):
        with db() as c:
            model(c, id)
            c.execute('DELETE FROM models WHERE id=?', (id,))
        # Files in the read-only library are never touched.
        shutil.rmtree(uploads / id, ignore_errors=True)
        return jsonify(ok=True)

    def add_file(c, id, name, path, kind, external=False, sha=''):
        fid = str(uuid.uuid4())
        stat = path.stat()
        c.execute(
            'INSERT INTO files (id,model_id,name,path,size,kind,external,sha256,mtime_ns,hash_mtime_ns,hash_size) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (
                fid,
                id,
                name,
                str(path),
                stat.st_size,
                kind,
                int(external),
                sha,
                stat.st_mtime_ns,
                stat.st_mtime_ns if sha else 0,
                stat.st_size if sha else 0,
            ),
        )
        if kind == 'image':
            c.execute("UPDATE models SET cover_id=? WHERE id=? AND cover_id=''", (fid, id))
        return fid

    services = LibraryServices(db, library, uploads, MODELS, IMAGES, DOCUMENTS, insert_model, add_file, now)
    app.extensions['library_services'] = services
    app.extensions['source_imports'] = SourceImports(
        app, db, data, library, model, add_file, lambda *args: fetch_public(*args), now
    )
    app.extensions['makerworld_bridge'] = MakerWorldBridge(
        app, db, data, insert_model, add_file, model, fetch_public, now
    )

    app.extensions['collection_schedules'] = CollectionSchedules(
        app, db, app.extensions['makerworld_bridge'], lambda *args: fetch_public(*args), now
    )
    register_catalog_tools(app, db, data, library, model, now)
    register_projects(app, db, data, library, model, now)
    register_slicers(app, db, data, library)
    # Live printer status connects to printers only in the running server, never in tests.
    app.extensions['printer_monitor'] = PrinterMonitor(db)
    register_printer_live(app, db)
    register_alerts(app, db)
    register_filament(app, db)
    register_print_history(app, db, data)
    register_energy(app, db)
    register_stats(app, db)

    @app.get('/api/watch')
    def watch_status():
        return jsonify(services.settings())

    @app.patch('/api/watch')
    def watch_configure():
        return jsonify(services.configure(request.get_json()))

    @app.post('/api/watch/scan')
    def watch_scan():
        return jsonify(services.scan())

    @app.get('/api/watch/review')
    def watch_review_list():
        return jsonify(items=services.reviews())

    @app.post('/api/watch/review')
    def watch_review_apply():
        payload = request.get_json()
        return jsonify(services.review(payload.get('ids'), payload.get('action')))

    @app.post('/api/files/lookup')
    def file_lookup():
        return jsonify(matches=services.find_file_matches(request.get_json().get('files')))

    @app.get('/api/duplicates')
    def duplicates():
        return jsonify(services.duplicate_report())

    @app.post('/api/duplicates/scan')
    def duplicate_scan():
        return jsonify(services.start_duplicates()), 202

    @app.post('/api/models/<id>/files')
    def upload_files(id):
        items = request.files.getlist('files')
        if not items:
            raise ValueError('Choose files to upload.')
        if any(Path(f.filename).suffix.lower() not in MODELS | IMAGES | DOCUMENTS for f in items):
            raise ValueError('Use STL, 3MF, OBJ, STEP, ZIP, JPG, PNG, WebP, GIF or PDF files.')
        folder = uploads / id
        with db() as c:
            model(c, id)
            folder.mkdir(exist_ok=True)
            saved = []
            try:
                for f in items:
                    name = secure_filename(f.filename) or 'file'
                    path = folder / (str(uuid.uuid4()) + Path(name).suffix.lower())
                    saved.append(path)
                    f.save(path)
                    kind = file_kind(path.suffix)
                    if kind == 'document' and not is_pdf(path):
                        raise ValueError(name + ' is not a PDF file.')
                    digest = hashlib.sha256()
                    with path.open('rb') as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                            digest.update(chunk)
                    sha = digest.hexdigest()
                    duplicate = (
                        c.execute('SELECT id FROM files WHERE model_id=? AND sha256=?', (id, sha)).fetchone()
                        if sha
                        else None
                    )
                    if duplicate:
                        path.unlink()
                        continue
                    add_file(c, id, name, path, kind, sha=sha)
                return jsonify(model(c, id))
            except Exception:
                for p in saved:
                    p.unlink(missing_ok=True)
                raise

    @app.get('/api/files/<fid>')
    def get_file(fid):
        with db() as c:
            f = c.execute('SELECT * FROM files WHERE id=?', (fid,)).fetchone()
        if not f:
            abort(404)
        path = Path(f['path']).resolve()
        root = library if f['external'] else uploads
        if not path.is_relative_to(root) or not path.is_file():
            abort(404, 'File no longer exists at its original location.')
        download = request.args.get('download') == '1'
        if f['kind'] == 'document' and not download:
            # Opens in the browser's own PDF reader. The type is fixed, never guessed
            # from the file, so a file that only claims to be a PDF cannot run as a page.
            # Page rules such as object-src stop some built-in readers, so only framing is refused.
            response = send_file(path, mimetype='application/pdf', download_name=f['name'], conditional=True)
            response.headers['Content-Security-Policy'] = "frame-ancestors 'none'"
            return response
        return send_file(
            path,
            as_attachment=f['kind'] != 'image' or download,
            download_name=f['name'],
            conditional=True,
        )

    @app.get('/api/files/<fid>/mesh')
    def file_mesh(fid):
        with db() as c:
            f = c.execute('SELECT * FROM files WHERE id=? AND kind=?', (fid, 'model')).fetchone()
        if not f:
            abort(404)
        path = Path(f['path']).resolve()
        root = library if f['external'] else uploads
        if not path.is_relative_to(root) or not path.is_file():
            abort(404, 'File no longer exists at its original location.')
        if path.suffix.lower() not in MESH_FORMATS:
            abort(422, '3D preview supports STL, OBJ, 3MF and model ZIP files.')
        try:
            mesh = cached_mesh(path, data / 'meshes')
        except ValueError as exc:
            abort(422, str(exc))
        return send_file(mesh, mimetype='model/stl', conditional=True, max_age=86400)

    @app.get('/api/models/<id>/thumbnail')
    def thumbnail(id):
        with db() as c:
            model(c, id)
            files = [dict(f) for f in c.execute('SELECT * FROM files WHERE model_id=? AND kind=?', (id, 'model'))]
        priority = {'.3mf': 0, '.stl': 1, '.obj': 2, '.zip': 3}
        files.sort(key=lambda f: priority.get(Path(f['name']).suffix.lower(), 99))
        for f in files:
            path = Path(f['path']).resolve()
            root = library if f['external'] else uploads
            if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in priority:
                continue
            try:
                preview = cached_preview(path, data / 'thumbnails', tint(id))
                return send_file(preview, mimetype='image/png', conditional=True)
            except ValueError:
                continue
        abort(404, 'No preview is available for this model. Add a cover photo using Edit model.')

    @app.post('/api/metadata')
    def metadata():
        url = str(request.get_json().get('url', '')).strip()
        try:
            body, content_type, final_url = fetch_public(url)
            if content_type not in ('text/html', 'application/xhtml+xml'):
                raise ValueError('This URL is not an HTML model page.')
            result = parse_source(body, final_url)
            result['source_url'] = url
            return jsonify(result)
        except Exception:
            return jsonify(
                error='This site did not share readable metadata. You can still save its link and add a title and photo yourself.',
                source_url=url,
            ), 422

    @app.post('/api/models/<id>/remote-image')
    def remote_image(id):
        image_url = request.get_json().get('url', '')
        body, mime, _ = fetch_public(image_url, 12_000_000)
        exts = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/gif': '.gif'}
        if mime not in exts:
            raise ValueError('This URL did not return a supported image.')
        with db() as c:
            model(c, id)
            folder = uploads / id
            folder.mkdir(exist_ok=True)
            path = folder / (str(uuid.uuid4()) + exts[mime])
            path.write_bytes(body)
            add_file(c, id, 'source-photo' + exts[mime], path, 'image')
            return jsonify(model(c, id))

    def scan():
        # Same rules as the folder watcher: one model per folder (or per root-level
        # file stem), symlinks skipped, only folders that contain a model file.
        groups = services.inventory()
        with db() as c:
            existing = {r[0] for r in c.execute('SELECT import_key FROM models WHERE import_key IS NOT NULL')}
        return [(k, [Path(f['path']) for f in files]) for k, files in groups.items() if 'folder:' + k not in existing]

    @app.get('/api/scan')
    def preview_scan():
        groups = scan()
        return jsonify(
            groups=[
                {'key': k, 'title': Path(k).name.replace('_', ' ').replace('-', ' '), 'files': len(ps)}
                for k, ps in groups
            ]
        )

    @app.post('/api/scan')
    def import_scan():
        selected = request.get_json().get('keys', [])
        if not isinstance(selected, list):
            raise ValueError('Choose folders to import.')
        count = 0
        with db() as c:
            for key, paths in scan():
                if key not in selected:
                    continue
                id = insert_model(
                    c, {'title': Path(key).name.replace('_', ' ').replace('-', ' '), 'tags': []}, 'folder:' + key
                )
                for p in paths:
                    add_file(c, id, p.name, p, file_kind(p.suffix), external=True)
                count += 1
        return jsonify(imported=count)

    @app.get('/api/export')
    def export():
        with db() as c:
            records = load_models(c)
        response = jsonify(format='forma-catalog-v1', exported_at=now(), models=records)
        response.headers['Content-Disposition'] = 'attachment; filename="forma-catalog.json"'
        return response

    @app.get('/api/backup')
    def backup():
        # Disk-backed archive avoids retaining the complete model library in RAM.
        archive = tempfile.TemporaryFile()
        try:
            with tempfile.TemporaryDirectory() as temp:
                snapshot = Path(temp) / 'forma.sqlite3'
                with db() as source, sqlite3.connect(snapshot) as target:
                    source.backup(target)
                with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
                    z.write(snapshot, 'forma.sqlite3')
                    for folder in (uploads, data / PHOTO_FOLDER):
                        for p in folder.rglob('*'):
                            if p.is_file():
                                z.write(p, str(p.relative_to(data)))
            archive.seek(0)
            # The WSGI file wrapper closes and removes the temporary archive.
            return send_file(archive, as_attachment=True, download_name='forma-backup.zip', mimetype='application/zip')
        except Exception:
            archive.close()
            raise

    # Every module has created its tables by now; apply numbered schema changes.
    migrate(db)

    if start_watcher:
        services.start()
        app.extensions['collection_schedules'].start()
        app.extensions['printer_monitor'].start()
        app.extensions['alerts'].start()
        app.extensions['print_recorder'].start()
        app.extensions['energy'].start()
    return app


def require_password(app):
    # Without a password every catalog, file and settings route is open to anyone
    # who can reach the port. Refuse to start unless the owner explicitly opts in.
    if app.extensions['account'].enabled() or os.environ.get('FORMA_ALLOW_NO_PASSWORD') == '1':
        return
    raise SystemExit(
        'Forma will not start without a password. Set FORMA_PASSWORD on the container '
        '(it seeds the owner account on first start). To run without sign-in on a fully '
        'trusted network anyway, set FORMA_ALLOW_NO_PASSWORD=1.'
    )


def proxy_options():
    """Waitress settings for a reverse proxy, so each visitor has their own limit on wrong passwords.

    Only a named proxy is believed. Anyone else could claim to be a new visitor on every guess.
    """
    proxy = os.environ.get('FORMA_TRUSTED_PROXY', '').strip()
    if not proxy:
        return {}
    try:
        ipaddress.ip_address(proxy)
    except ValueError:
        raise SystemExit("Set FORMA_TRUSTED_PROXY to your reverse proxy's IP address, such as 192.168.1.20.") from None
    return {'trusted_proxy': proxy, 'trusted_proxy_headers': {'x-forwarded-for', 'x-forwarded-proto'}}


def server_threads(camera_viewers):
    return int(os.environ.get('FORMA_THREADS', '0')) or 8 + camera_viewers


if __name__ == '__main__':
    from waitress import serve
    from printer_camera import MAX_VIEWERS

    forma = create_app(start_watcher=True)
    require_password(forma)
    serve(
        forma,
        host=os.environ.get('HOST', '0.0.0.0'),
        port=int(os.environ.get('PORT', '8080')),
        # Each live camera view holds a thread for as long as it is open, and live views are
        # capped at FORMA_CAMERA_VIEWERS (default 6), so 8 threads always stay free for the app.
        threads=server_threads(MAX_VIEWERS),
        max_request_body_size=512 * 1024 * 1024,
        **proxy_options(),
    )
