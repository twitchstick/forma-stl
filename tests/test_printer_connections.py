import json
import logging
import tempfile
import unittest
import zipfile
import io
from pathlib import Path
from app import create_app
from printer_connections import clean_host, clean_serial, connection_values, public_printer

SECRET = 'Zq81xLm4'


class PrinterConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root / 'data', self.root / 'library')
        self.c = self.app.test_client()
        self.h = {'X-Forma-Request': '1'}
        # Tests never contact a real network address; see test_printer_status for the real client.
        self.app.extensions['printer_test_connection'] = lambda *args: {'result': 'unreachable', 'message': 'stub'}

    def tearDown(self):
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def add(self, **extra):
        body = {'name': 'Workshop P1S', 'width': 256, 'depth': 256, 'height': 250, **extra}
        r = self.c.post('/api/printers', json=body, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def stored(self, id):
        with self.app.extensions['library_services'].db() as c:
            return dict(c.execute('SELECT * FROM printers WHERE id=?', (id,)).fetchone())

    def listed(self, id):
        return next(p for p in self.c.get('/api/printers').json if p['id'] == id)

    def test_connection_fields_saved_and_code_never_returned(self):
        id = self.add(
            conn_kind='bambu', host=' 192.0.2.57 ', serial='01p00a123456789', access_code=SECRET, conn_enabled=True
        )
        row = self.stored(id)
        self.assertEqual(row['access_code'], SECRET)
        self.assertEqual((row['host'], row['serial'], row['conn_enabled']), ('192.0.2.57', '01P00A123456789', 1))
        listed = self.listed(id)
        self.assertNotIn('access_code', listed)
        self.assertIs(listed['has_access_code'], True)
        self.assertIs(listed['conn_enabled'], True)
        self.assertEqual(listed['conn_kind'], 'bambu')
        # Nowhere in any printer, status or export response.
        for path in ('/api/printers', '/api/printers/status', '/api/printers/' + id + '/status', '/api/export'):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertNotIn(SECRET, r.get_data(as_text=True), path)
            self.assertNotIn('access_code', r.get_data(as_text=True).replace('has_access_code', ''), path)
        # The full backup is a database snapshot, so it necessarily holds the code (documented).
        r = self.c.get('/api/backup')
        body = r.data
        r.close()
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertIn('forma.sqlite3', z.namelist())

    def test_patch_keeps_blank_or_omitted_code_and_can_clear(self):
        id = self.add(conn_kind='bambu', host='printer.local', serial='ABC123456', access_code=SECRET)
        r = self.c.patch('/api/printers/' + id, json={'name': 'Renamed'}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(self.stored(id)['access_code'], SECRET)
        r = self.c.patch('/api/printers/' + id, json={'access_code': '', 'host': '198.51.100.9'}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(self.stored(id)['access_code'], SECRET)
        self.assertEqual(self.stored(id)['host'], '198.51.100.9')
        r = self.c.patch('/api/printers/' + id, json={'access_code': 'NewCode9'}, headers=self.h)
        self.assertEqual(self.stored(id)['access_code'], 'NewCode9')
        self.assertNotIn('NewCode9', r.get_data(as_text=True))
        r = self.c.patch('/api/printers/' + id, json={'clear_access_code': True}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.stored(id)['access_code'], '')
        self.assertIs(self.listed(id)['has_access_code'], False)

    def test_validation_messages_never_echo_the_code(self):
        bad_code = 'has space secret'
        r = self.c.post(
            '/api/printers',
            json={'name': 'X', 'width': 1, 'depth': 1, 'height': 1, 'conn_kind': 'bambu', 'access_code': bad_code},
            headers=self.h,
        )
        self.assertEqual(r.status_code, 400)
        self.assertNotIn(bad_code, r.get_data(as_text=True))
        self.assertNotIn('space', r.json['error'].replace('spaces', ''))
        # Enabling needs every field.
        r = self.c.post(
            '/api/printers',
            json={'name': 'X', 'width': 1, 'depth': 1, 'height': 1, 'conn_kind': 'bambu', 'conn_enabled': True},
            headers=self.h,
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn('IP address', r.json['error'])
        for field, value in (
            ('host', 'http://192.0.2.5'),
            ('host', '192.0.2.5:8883'),
            ('host', '192.0.2.256'),
            ('host', '192.0.2.5/path'),
            ('host', 'bad_host!'),
            ('serial', 'ABC-123'),
            ('serial', 'A1'),
            ('serial', 'A' * 40),
            ('conn_kind', 'octoprint'),
            ('conn_enabled', 'maybe'),
        ):
            r = self.c.post(
                '/api/printers', json={'name': 'X', 'width': 1, 'depth': 1, 'height': 1, field: value}, headers=self.h
            )
            self.assertEqual(r.status_code, 400, (field, value))

    def test_no_logs_contain_the_code(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        root = logging.getLogger()
        root.addHandler(handler)
        self.app.logger.addHandler(handler)
        try:
            id = self.add(conn_kind='bambu', host='192.0.2.57', serial='ABC123456', access_code=SECRET)
            self.c.patch('/api/printers/' + id, json={'serial': 'bad serial!'}, headers=self.h)
            self.c.patch('/api/printers/' + id, json={'access_code': 'x y'}, headers=self.h)
            self.c.get('/api/printers/' + id + '/status')
            self.c.get('/api/printers/' + id + '/camera.jpg')
            self.c.post('/api/printers/test', json={'id': id}, headers=self.h)
        finally:
            root.removeHandler(handler)
            self.app.logger.removeHandler(handler)
        self.assertFalse([m for m in records if SECRET in m])

    def test_status_api(self):
        connected = self.add(conn_kind='bambu', host='192.0.2.57', serial='ABC123456', access_code=SECRET)
        plain = self.add(name='Snapmaker U1')
        r = self.c.get('/api/printers/status')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json['poll_seconds'], 3)
        by_id = {p['id']: p for p in r.json['printers']}
        self.assertEqual(by_id[plain]['connection']['state'], 'not_configured')
        self.assertEqual(by_id[connected]['connection']['state'], 'disabled')
        self.assertIsNone(by_id[connected]['status'])
        self.assertEqual(set(by_id[connected]), {'id', 'name', 'preset', 'connection', 'status'})
        one = self.c.get('/api/printers/' + connected + '/status').json['printer']
        self.assertEqual(one['name'], 'Workshop P1S')
        self.assertEqual(self.c.get('/api/printers/nope/status').status_code, 404)
        self.assertEqual(self.c.get('/api/printers/' + plain + '/camera.jpg').status_code, 404)
        self.assertEqual(self.c.get('/api/printers/' + plain + '/camera.mjpeg').status_code, 404)
        self.assertNotIn(SECRET, r.get_data(as_text=True))

    def test_printer_pages_load_the_app(self):
        for path in ('/printers', '/printers/abc-123'):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(b'/static/printers.js', r.data)
            r.close()

    def test_connection_test_uses_saved_code_and_never_returns_it(self):
        id = self.add(conn_kind='bambu', host='192.0.2.57', serial='ABC123456', access_code=SECRET)
        calls = []

        def fake_test(host, serial, code):
            calls.append((host, serial, code))
            return {'result': 'auth_failed', 'message': 'The printer refused the access code.'}

        self.app.extensions['printer_test_connection'] = fake_test
        r = self.c.post('/api/printers/test', json={'id': id, 'host': '192.0.2.58', 'access_code': ''}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json['result'], 'auth_failed')
        self.assertEqual(calls, [('192.0.2.58', 'ABC123456', SECRET)])
        self.assertNotIn(SECRET, r.get_data(as_text=True))
        # Typed values win; nothing is saved by testing.
        self.c.post(
            '/api/printers/test',
            json={'host': '198.51.100.2', 'serial': 'XYZ987654', 'access_code': 'Other123'},
            headers=self.h,
        )
        self.assertEqual(calls[-1], ('198.51.100.2', 'XYZ987654', 'Other123'))
        self.assertEqual(self.stored(id)['host'], '192.0.2.57')
        r = self.c.post('/api/printers/test', json={'host': '198.51.100.2'}, headers=self.h)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.post('/api/printers/test', json={'id': id}).status_code, 403)

    def test_helpers(self):
        self.assertEqual(clean_host('Goliath3D.local.'), 'goliath3d.local')
        self.assertEqual(clean_host(' 192.0.2.250 '), '192.0.2.250')
        self.assertEqual(clean_serial(' 0948ad1b2c3d4e5 '), '0948AD1B2C3D4E5')
        p = public_printer({'id': 'a', 'access_code': SECRET, 'conn_enabled': 1})
        self.assertEqual(p, {'id': 'a', 'has_access_code': True, 'conn_enabled': True})
        self.assertNotIn(SECRET, json.dumps(p))
        # Kind none never leaves a connection switched on.
        self.assertEqual(connection_values({'conn_enabled': True})['conn_enabled'], 0)


if __name__ == '__main__':
    unittest.main()
