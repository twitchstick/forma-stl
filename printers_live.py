"""Read-only live printer routes: status, connection test and cameras."""

import re
import threading
from datetime import datetime, timezone

from flask import Response, abort, jsonify, request, send_from_directory

from printer_camera import BOUNDARY, CameraError, CameraHub
from printer_connections import KINDS, clean_access_code, clean_host, clean_serial
from printer_moonraker import test_connection as test_moonraker
from printer_status import test_connection

POLL_SECONDS = 3


def register_printer_live(app, db):
    monitor = app.extensions['printer_monitor']
    cameras = CameraHub()
    app.extensions['camera_hub'] = cameras

    def printer_row(id):
        with db() as c:
            row = c.execute('SELECT * FROM printers WHERE id=?', (id,)).fetchone()
        if not row:
            abort(404, 'Printer not found.')
        return dict(row)

    app.extensions.setdefault('printer_test_connection', test_connection)
    app.extensions.setdefault('printer_test_moonraker', test_moonraker)
    testing = threading.Lock()

    def now_iso():
        return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')

    @app.get('/printers')
    @app.get('/printers/<id>')
    def printer_pages(id=None):
        # The dashboard and live printer pages are drawn in the browser; deep links load the app shell.
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/printers/status')
    def all_printer_status():
        # Polled by the browser every few seconds; each call is quick and holds no thread.
        return jsonify(
            printers=app.extensions['filament'].decorate(monitor.all()), now=now_iso(), poll_seconds=POLL_SECONDS
        )

    @app.get('/api/printers/<id>/status')
    def printer_status(id):
        [printer] = app.extensions['filament'].decorate([monitor.status(printer_row(id))])
        return jsonify(printer=printer, now=now_iso(), poll_seconds=POLL_SECONDS)

    @app.post('/api/printers/test')
    def printer_test():
        """Read-only check of connection settings (saved or typed in the form). Never changes anything."""
        p = request.get_json()
        if not isinstance(p, dict):
            raise ValueError('Send the connection settings as an object.')
        saved = printer_row(p['id']) if p.get('id') else {}
        kind = p.get('conn_kind') or saved.get('conn_kind') or 'bambu'
        if kind not in KINDS:
            raise ValueError('Choose a supported connection type.')
        if saved.get('conn_kind') != kind:
            saved = {**saved, 'access_code': ''}  # Never try one printer's code on another kind.
        host = clean_host(p['host']) if p.get('host') else saved.get('host', '')
        serial = clean_serial(p['serial']) if p.get('serial') else saved.get('serial', '')
        code = clean_access_code(p['access_code']) if p.get('access_code') else saved.get('access_code', '')
        if kind == 'moonraker' and not host:
            raise ValueError('Enter the IP address first.')
        if kind == 'bambu' and not (host and serial and code):
            raise ValueError('Enter the IP address, serial number and access code first.')
        if monitor.fake:
            return jsonify(result='online', message='Development preview: no printer was contacted.')
        if not testing.acquire(blocking=False):
            return jsonify(error='A connection test is already running. Try again in a moment.'), 429
        try:
            if kind == 'moonraker':
                return jsonify(app.extensions['printer_test_moonraker'](host, code))
            return jsonify(app.extensions['printer_test_connection'](host, serial, code))
        finally:
            testing.release()

    def camera_row(id):
        row = printer_row(id)
        ready = row['conn_kind'] and row['conn_enabled'] and row['host']
        if not ready or not (row['access_code'] or row['conn_kind'] == 'moonraker' or cameras.fake):
            abort(404, 'Connect this printer to see its camera.')
        status = monitor.status(row).get('status') or {}
        return row, status.get('camera')

    @app.get('/api/printers/<id>/camera.jpg')
    def printer_camera_snapshot(id):
        row, kind = camera_row(id)
        try:
            frame = cameras.snapshot(row, kind)
        except CameraError as exc:
            return jsonify(error=str(exc)), 503
        response = Response(frame, mimetype='image/jpeg')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/api/printers/<id>/camera/video')
    def printer_camera_video(id):
        """The video since the last piece this viewer has. Asked a few times a second while watching."""
        row, kind = camera_row(id)
        after = request.args.get('after', '0')
        after = int(after) if re.fullmatch(r'[0-9]{1,15}', after) else 0
        try:
            found = cameras.video(row, kind, request.args.get('session', ''), after)
        except CameraError as exc:
            return jsonify(error=str(exc)), 503
        if found is None:
            return jsonify(error='This camera sends pictures, not video.'), 409
        session, last, body, begins = found
        if not body:
            return Response(status=204)
        response = Response(body, mimetype='video/mp4')
        response.headers['X-Forma-Session'] = session
        response.headers['X-Forma-Last'] = str(last)
        if begins:
            response.headers['X-Forma-Codec'] = cameras.stream(row, kind).video.codec
        return response

    @app.get('/api/printers/<id>/camera.mjpeg')
    def printer_camera_stream(id):
        row, kind = camera_row(id)
        if not cameras.acquire():
            return jsonify(error='Too many live camera views are open. Close one and try again.'), 429
        try:
            body = cameras.mjpeg(row, kind)
        except Exception:
            cameras.release()
            raise
        response = Response(body, mimetype='multipart/x-mixed-replace; boundary=' + BOUNDARY)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Accel-Buffering'] = 'no'
        return response

    def forget_removed_cameras():
        with db() as c:
            keep = {r[0] for r in c.execute("SELECT id FROM printers WHERE conn_kind!='' AND conn_enabled=1")}
        cameras.forget(keep)

    monitor.listeners.append(forget_removed_cameras)
    return cameras
