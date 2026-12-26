import tempfile
import unittest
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

    def test_create_list_rename_recolor_archive_delete(self):
        a = self.project()
        b = self.project('Garden', BLUE)
        projects = self.c.get('/api/projects').json
        self.assertEqual([p['name'] for p in projects], ['Desk set', 'Garden'])
        self.assertEqual(projects[0]['color'], RED)
        self.assertEqual(projects[0]['archived'], False)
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


if __name__ == '__main__':
    unittest.main()
