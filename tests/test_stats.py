import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root / 'data', self.root / 'library')
        self.c = self.app.test_client()
        self.db = self.app.extensions['library_services'].db
        with self.db() as c:
            c.execute(
                "INSERT INTO printers(id,name,width,depth,height,nozzle) VALUES ('p1','Renamed P1S',256,256,256,0.4)"
            )

    def tearDown(self):
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def job(self, id, start, end, state='success', printer='p1', **more):
        row = {
            'id': id,
            'printer_id': printer,
            'printer_name': 'Old name',
            'name': 'Print ' + id,
            'state': state,
            'started_at': start,
            'ended_at': end,
            'last_seen_at': end or start,
            **more,
        }
        with self.db() as c:
            c.execute(f'INSERT INTO print_jobs({",".join(row)}) VALUES ({",".join("?" * len(row))})', (*row.values(),))

    def used(self, id, job, grams, cost, source='printer'):
        with self.db() as c:
            c.execute(
                'INSERT INTO filament_usage(id,job_id,grams,cost,source,name,color,created_at) '
                "VALUES (?,?,?,?,?,'PLA','#112233','2026-12-01T00:00:00+00:00')",
                (id, job, grams, cost, source),
            )

    def stats(self, since=''):
        r = self.c.get('/api/stats', query_string={'since': since} if since else {})
        self.assertEqual(r.status_code, 200, r.data)
        return r.json

    def test_nothing_recorded_yet(self):
        self.assertEqual(self.stats(), {'prints': [], 'currency': 'USD', 'recorded': False, 'energy_problem': ''})

    def test_time_filament_and_names_of_each_print(self):
        self.job('a', '2026-12-01T10:00:00+00:00', '2026-12-01T12:30:00.5+00:00', approx=1)
        self.used('u1', 'a', 5, None)
        self.used('u2', 'a', 20.5, 0.41)
        [p] = self.stats()['prints']
        self.assertEqual((p['minutes'], p['approx'], p['state']), (150, True, 'success'))
        # A printer that is still here goes by its present name.
        self.assertEqual((p['printer_id'], p['printer']), ('p1', 'Renamed P1S'))
        self.assertEqual([(u['grams'], u['cost']) for u in p['usage']], [(20.5, 0.41), (5, None)])

    def test_a_removed_printer_keeps_its_prints(self):
        self.job('a', '2026-12-01T10:00:00+00:00', '2026-12-01T11:00:00+00:00', printer=None)
        [p] = self.stats()['prints']
        self.assertEqual((p['printer_id'], p['printer']), (None, 'Old name'))

    def test_running_prints_and_corrections_by_hand_do_not_count(self):
        self.job('a', '2026-12-01T10:00:00+00:00', '2026-12-01T11:00:00+00:00')
        self.used('u1', 'a', 100, 2, source='adjust')
        self.job('b', '2026-12-02T10:00:00+00:00', None, 'printing')
        self.job('c', '2026-12-02T10:00:00+00:00', None, 'paused')
        prints = self.stats()['prints']
        self.assertEqual([(p['id'], p['usage']) for p in prints], [('a', [])])

    def test_period_starts_at_the_owners_midnight(self):
        self.job('before', '2026-12-01T04:59:59.9+00:00', '2026-12-01T06:00:00+00:00')
        self.job('first', '2026-12-01T05:00:00+00:00', '2026-12-01T06:00:00+00:00')
        self.job('later', '2026-12-01T05:00:00.2+00:00', '2026-12-01T06:00:00+00:00')
        for since in ('2026-12-01T00:00:00-05:00', '2026-12-01T05:00:00.000Z'):
            self.assertEqual([p['id'] for p in self.stats(since)['prints']], ['first', 'later'])
        # Prints exist, though not in this period.
        empty = self.stats('2027-01-01T00:00:00Z')
        self.assertEqual((empty['prints'], empty['recorded']), ([], True))

    def test_bad_start_is_refused(self):
        for since in ('yesterday', '2026-12-01', '2026-12-01T00:00:00', "' OR 1=1 --"):
            with self.subTest(since):
                self.assertEqual(self.c.get('/api/stats', query_string={'since': since}).status_code, 400)

    def test_page_needs_sign_in_and_returns_there(self):
        with self.c.get('/stats') as r:
            self.assertIn(b'id="stats"', r.data)
        with patch.dict(os.environ, {'FORMA_PASSWORD': 'a-test-password'}):
            with self.c.get('/stats') as r:
                self.assertEqual(r.status_code, 401)
                self.assertIn(b'login-form', r.data)
            self.assertEqual(self.c.get('/api/stats').status_code, 401)


if __name__ == '__main__':
    unittest.main()
