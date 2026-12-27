"""Read-only live printer routes: status, connection test and cameras."""

from flask import Response, abort, jsonify

from printer_camera import BOUNDARY, CameraError, CameraHub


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

    def camera_row(id):
        row = printer_row(id)
        ready = row['conn_kind'] == 'bambu' and row['conn_enabled'] and row['host']
        if not ready or not (row['access_code'] or cameras.fake):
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
            keep = {r[0] for r in c.execute("SELECT id FROM printers WHERE conn_kind='bambu' AND conn_enabled=1")}
        cameras.forget(keep)

    monitor.listeners.append(forget_removed_cameras)
    return cameras
