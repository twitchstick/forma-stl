import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from app import create_app
from projects import PROJECT_COLORS, STAGES

RED, BLUE = PROJECT_COLORS[0], PROJECT_COLORS[5]


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root / 'data', self.root / 'library')
        self.c = self.app.test_client()
        self.h = {'X-Forma-Request': '1'}

    def tearDown(self):
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def project(self, name='Desk set', color=RED):
        r = self.c.post('/api/projects', json={'name': name, 'color': color}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def patch(self, path, payload, status=200):
        r = self.c.patch(path, json=payload, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json

    def test_palette_and_stages(self):
        self.assertEqual(len(PROJECT_COLORS), 10)
        self.assertEqual(STAGES, ('Backlog', 'Ready', 'Queued', 'Printing', 'Done', 'Failed'))
        # The board offers exactly the palette and columns the server accepts.
        script = (Path(__file__).resolve().parent.parent / 'static' / 'projects.js').read_text()
        for color in PROJECT_COLORS:
            self.assertIn("'" + color + "'", script)
        self.assertIn('[' + ', '.join("'" + s + "'" for s in STAGES) + ']', script)

    def test_create_list_rename_recolor_archive_delete(self):
        a = self.project()
        b = self.project('Garden', BLUE)
        projects = self.c.get('/api/projects').json
        self.assertEqual([p['name'] for p in projects], ['Desk set', 'Garden'])
        self.assertEqual(projects[0]['color'], RED)
        self.assertEqual(projects[0]['archived'], False)
        self.assertEqual(projects[0]['plates'], [])
        self.patch('/api/projects/' + a, {'name': '  Desk organizers  ', 'color': BLUE})
        p = next(p for p in self.c.get('/api/projects').json if p['id'] == a)
        self.assertEqual((p['name'], p['color']), ('Desk organizers', BLUE))
        # Reorder: move the second project to the front.
        self.patch('/api/projects/' + b, {'position': 0})
        self.assertEqual([p['id'] for p in self.c.get('/api/projects').json], [b, a])
        self.patch('/api/projects/' + a, {'archived': True})
        self.assertEqual([p['id'] for p in self.c.get('/api/projects').json], [b])
        archived = self.c.get('/api/projects?archived=1').json
        self.assertEqual([(p['id'], p['archived']) for p in archived], [(b, False), (a, True)])
        self.assertEqual(self.c.delete('/api/projects/' + a, headers=self.h).status_code, 200)
        self.assertEqual([p['id'] for p in self.c.get('/api/projects?archived=1').json], [b])
        self.assertEqual(self.c.delete('/api/projects/' + a, headers=self.h).status_code, 404)
        self.patch('/api/projects/missing', {'name': 'x'}, 404)

    def test_validation(self):
        for payload in (
            {'name': 'Desk', 'color': '#123456'},
            {'name': 'Desk', 'color': 'red'},
            {'name': 'Desk'},
            {'name': '', 'color': RED},
            {'name': '   ', 'color': RED},
            {'name': 'x' * 101, 'color': RED},
            {'name': 5, 'color': RED},
        ):
            r = self.c.post('/api/projects', json=payload, headers=self.h)
            self.assertEqual(r.status_code, 400, payload)
            self.assertTrue(r.json['error'])
        self.assertEqual(
            self.c.post('/api/projects', json={'name': 'x' * 100, 'color': RED.upper()}, headers=self.h).status_code,
            201,
        )
        a = self.project()
        self.patch('/api/projects/' + a, {'color': '#000000'}, 400)
        self.patch('/api/projects/' + a, {'name': ''}, 400)
        self.patch('/api/projects/' + a, {'archived': 'yes'}, 400)
        self.patch('/api/projects/' + a, {'position': -1}, 400)
        # Changes need the request header, as everywhere else in Forma.
        self.assertEqual(self.c.post('/api/projects', json={'name': 'A', 'color': RED}).status_code, 403)

    # ---------- Plates ----------

    def model(self, title='Desk tray', files=()):
        m = self.c.post('/api/models', json={'title': title}, headers=self.h).json
        for body, name in files:
            r = self.c.post(
                '/api/models/' + m['id'] + '/files', data={'files': (io.BytesIO(body), name)}, headers=self.h
            )
            self.assertEqual(r.status_code, 200, r.json)
            m = r.json
        return m

    def printer(self, name='Bambu X1C'):
        r = self.c.post('/api/printers', json={'name': name, 'width': 256, 'depth': 256, 'height': 256}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def plate(self, project, status=201, **payload):
        payload.setdefault('title', 'Plate 1')
        r = self.c.post('/api/projects/' + project + '/plates', json=payload, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json.get('id')

    def plates(self, project=None):
        result = []
        for p in self.c.get('/api/projects?archived=1').json:
            if project in (None, p['id']):
                result += p['plates']
        return result

    def board(self, project):
        """{stage: [title, ...]} in position order, checking positions are 0..n-1."""
        columns = {}
        for plate in sorted(self.plates(project), key=lambda x: x['position']):
            columns.setdefault(plate['stage'], []).append(plate)
        for stage, items in columns.items():
            self.assertEqual([x['position'] for x in items], list(range(len(items))), stage)
        return {stage: [x['title'] for x in items] for stage, items in columns.items()}

    def test_add_edit_delete_plate_with_links(self):
        a = self.project()
        m = self.model(files=[(b'solid a\nendsolid a\n', 'tray.stl'), (b'\x89PNG', 'photo.png')])
        stl = next(f['id'] for f in m['files'] if f['kind'] == 'model')
        printer = self.printer()
        id = self.plate(
            a,
            title=' Plate 2 \u2013 lid ',
            model_id=m['id'],
            file_id=stl,
            printer_id=printer,
            print_minutes=135,
            notes='PETG',
        )
        plate = self.plates()[0]
        self.assertEqual(plate['id'], id)
        self.assertEqual(plate['title'], 'Plate 2 \u2013 lid')
        self.assertEqual(plate['stage'], 'Backlog')
        self.assertEqual(plate['position'], 0)
        self.assertEqual(
            (plate['model_id'], plate['file_id'], plate['printer_id'], plate['print_minutes'], plate['notes']),
            (m['id'], stl, printer, 135, 'PETG'),
        )
        self.assertEqual(
            (plate['model_title'], plate['printer_name'], plate['file_name']), ('Desk tray', 'Bambu X1C', 'tray.stl')
        )
        # A file on its own links its model too.
        other = self.plate(a, title='Base', file_id=stl, stage='Ready')
        self.assertEqual(next(p for p in self.plates() if p['id'] == other)['model_id'], m['id'])
        self.patch('/api/plates/' + id, {'title': 'Lid', 'print_minutes': None, 'printer_id': '', 'notes': ''})
        plate = next(p for p in self.plates() if p['id'] == id)
        self.assertEqual(
            (plate['title'], plate['print_minutes'], plate['printer_id'], plate['notes']), ('Lid', None, None, '')
        )
        self.assertEqual(plate['file_id'], stl)  # Untouched fields stay.
        self.assertEqual(self.c.delete('/api/plates/' + id, headers=self.h).status_code, 200)
        self.assertEqual([p['id'] for p in self.plates()], [other])
        self.assertEqual(self.c.delete('/api/plates/' + id, headers=self.h).status_code, 404)
        self.patch('/api/plates/' + id, {'title': 'x'}, 404)
        self.plate('missing', 404)

    def test_plate_validation(self):
        a = self.project()
        m = self.model(files=[(b'solid a\nendsolid a\n', 'tray.stl'), (b'\x89PNG', 'photo.png')])
        other = self.model('Vase', files=[(b'solid v\nendsolid v\n', 'vase.stl')])
        stl = next(f['id'] for f in m['files'] if f['kind'] == 'model')
        photo = next(f['id'] for f in m['files'] if f['kind'] == 'image')
        for bad in (
            {'title': ''},
            {'title': 'x' * 201},
            {'stage': 'Doing'},
            {'print_minutes': 0},
            {'print_minutes': 20001},
            {'print_minutes': 12.5},
            {'print_minutes': '90'},
            {'print_minutes': True},
            {'model_id': 'missing'},
            {'file_id': 'missing'},
            {'file_id': photo},
            {'printer_id': 'missing'},
            {'model_id': other['id'], 'file_id': stl},
            {'notes': 5},
        ):
            self.plate(a, 400, **({'title': 'Plate'} | bad))
        self.plate(a, print_minutes=20000)
        self.plate(a, print_minutes=1)
        id = self.plate(a, model_id=m['id'], file_id=stl)
        self.patch('/api/plates/' + id, {'file_id': other['files'][0]['id']}, 400)
        self.patch('/api/plates/' + id, {'stage': 'Nope'}, 400)
        self.patch('/api/plates/' + id, {'position': -2}, 400)
        self.patch('/api/plates/' + id, {'project_id': 'missing'}, 400)
        # Changing only the model drops a file that belonged to the old one.
        self.patch('/api/plates/' + id, {'model_id': other['id']})
        plate = next(p for p in self.plates() if p['id'] == id)
        self.assertEqual((plate['model_id'], plate['file_id']), (other['id'], None))

    def test_moves_renumber_positions_within_project_and_stage(self):
        a, b = self.project(), self.project('Garden', BLUE)
        ids = {t: self.plate(a, title=t) for t in ('P1', 'P2', 'P3', 'P4')}
        g1 = self.plate(b, title='G1')
        self.assertEqual(self.board(a), {'Backlog': ['P1', 'P2', 'P3', 'P4']})
        # Reorder within the column.
        self.patch('/api/plates/' + ids['P4'], {'position': 0})
        self.assertEqual(self.board(a), {'Backlog': ['P4', 'P1', 'P2', 'P3']})
        self.patch('/api/plates/' + ids['P4'], {'position': 99})
        self.assertEqual(self.board(a), {'Backlog': ['P1', 'P2', 'P3', 'P4']})
        # Move to another column: appended by default, or at a position.
        self.patch('/api/plates/' + ids['P2'], {'stage': 'Queued'})
        self.patch('/api/plates/' + ids['P3'], {'stage': 'Queued', 'position': 0})
        self.assertEqual(self.board(a), {'Backlog': ['P1', 'P4'], 'Queued': ['P3', 'P2']})
        # Move to another project.
        self.patch('/api/plates/' + ids['P1'], {'project_id': b, 'stage': 'Backlog', 'position': 0})
        self.assertEqual(self.board(a), {'Backlog': ['P4'], 'Queued': ['P3', 'P2']})
        self.assertEqual(self.board(b), {'Backlog': ['P1', 'G1']})
        # Each stage of the board.
        for stage in STAGES:
            self.patch('/api/plates/' + g1, {'stage': stage})
            self.assertEqual(next(p for p in self.plates() if p['id'] == g1)['stage'], stage)
        # Deleting closes the gap.
        self.plate(a, title='P5', stage='Queued', position=1)
        self.assertEqual(self.board(a)['Queued'], ['P3', 'P5', 'P2'])
        self.c.delete('/api/plates/' + ids['P3'], headers=self.h)
        self.assertEqual(self.board(a)['Queued'], ['P5', 'P2'])

    def test_deleting_links_keeps_plates_and_deleting_project_removes_them(self):
        with self.app.extensions['library_services'].db() as c:
            self.assertEqual(c.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        a, b = self.project(), self.project('Garden', BLUE)
        m = self.model(files=[(b'solid a\nendsolid a\n', 'tray.stl')])
        printer = self.printer()
        keep = self.plate(
            a, title='Kept', model_id=m['id'], file_id=m['files'][0]['id'], printer_id=printer, print_minutes=30
        )
        self.plate(b, title='Gone')
        self.assertEqual(self.c.delete('/api/printers/' + printer, headers=self.h).status_code, 200)
        plate = next(p for p in self.plates() if p['id'] == keep)
        self.assertEqual((plate['printer_id'], plate['printer_name'], plate['model_id']), (None, None, m['id']))
        self.assertEqual(self.c.delete('/api/models/' + m['id'], headers=self.h).status_code, 200)
        plate = next(p for p in self.plates() if p['id'] == keep)
        self.assertEqual(
            (plate['model_id'], plate['file_id'], plate['title'], plate['print_minutes']), (None, None, 'Kept', 30)
        )
        self.assertEqual(self.c.delete('/api/projects/' + b, headers=self.h).status_code, 200)
        self.assertEqual([p['title'] for p in self.plates()], ['Kept'])
        with self.app.extensions['library_services'].db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM plates').fetchone()[0], 1)

    # ---------- Print time ----------

    def three_mf(self, slice_info=None, extra=None):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('[Content_Types].xml', '<Types/>')
            z.writestr('3D/3dmodel.model', '<model/>')
            if slice_info is not None:
                z.writestr('Metadata/slice_info.config', slice_info)
            for name, body in (extra or {}).items():
                z.writestr(name, body)
        return out.getvalue()

    def print_time(self, file_id, query=''):
        r = self.c.get('/api/files/' + file_id + '/print-time' + query)
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def test_print_time_from_sliced_3mf(self):
        sliced = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <header><header_item key="X-BBL-Client-Type" value="slicer"/></header>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="8101"/>
    <metadata key="weight" value="40.2"/>
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <metadata key="prediction" value="600"/>
  </plate>
</config>"""
        m = self.model(files=[(self.three_mf(sliced), 'desk.3mf')])
        fid = m['files'][0]['id']
        result = self.print_time(fid)
        self.assertEqual(result['minutes'], 136)  # 8101 s rounds up to 136 minutes.
        self.assertEqual(result['plates'], [{'index': 1, 'minutes': 136}, {'index': 2, 'minutes': 10}])
        self.assertEqual(self.print_time(fid, '?plate=2')['minutes'], 10)
        self.assertEqual(self.print_time(fid, '?plate=9')['minutes'], 136)
        self.assertEqual(self.c.get('/api/files/missing/print-time').status_code, 404)

    def test_print_time_is_null_for_unsliced_corrupt_and_other_files(self):
        unsliced = self.three_mf()
        no_prediction = self.three_mf('<config><plate><metadata key="index" value="1"/></plate></config>')
        bad_xml = self.three_mf('<config><plate>')
        zero = self.three_mf('<config><plate><metadata key="prediction" value="0"/></plate></config>')
        nan = self.three_mf('<config><plate><metadata key="prediction" value="nan"/></plate></config>')
        entity = self.three_mf(
            '<?xml version="1.0"?><!DOCTYPE c [<!ENTITY a "aaaa">]><config><plate>'
            '<metadata key="prediction" value="60"/></plate></config>'
        )
        huge = self.three_mf('<config>' + ' ' * (3 * 1024 * 1024) + '</config>')
        corrupt = self.three_mf('<config/>')[:40] + b'garbage' * 20
        m = self.model(
            files=[
                (b'solid a\nendsolid a\n', 'tray.stl'),
                (unsliced, 'plain.3mf'),
                (no_prediction, 'noprediction.3mf'),
                (bad_xml, 'badxml.3mf'),
                (zero, 'zero.3mf'),
                (nan, 'nan.3mf'),
                (entity, 'entity.3mf'),
                (huge, 'huge.3mf'),
                (corrupt, 'corrupt.3mf'),
                (b'not a zip at all', 'text.3mf'),
            ]
        )
        self.assertEqual(len(m['files']), 10)
        for f in m['files']:
            self.assertEqual(self.print_time(f['id']), {'minutes': None, 'plate': None, 'plates': []}, f['name'])
        # A file that has gone missing from disk is also just unknown.
        sliced = self.model(
            'Gone',
            files=[(self.three_mf('<config><plate><metadata key="prediction" value="60"/></plate></config>'), 'g.3mf')],
        )
        fid = sliced['files'][0]['id']
        self.assertEqual(self.print_time(fid)['minutes'], 1)
        with self.app.extensions['library_services'].db() as c:
            Path(c.execute('SELECT path FROM files WHERE id=?', (fid,)).fetchone()[0]).unlink()
        self.assertEqual(self.print_time(fid)['minutes'], None)


if __name__ == '__main__':
    unittest.main()
