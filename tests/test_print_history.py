import copy
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from app import create_app
from print_history import duration, find_plate, plain_name
from printer_fixtures import H2D_REPORT, P1S_FULL, camera_frame
from printer_status import REJECTED_COMMAND_HMS, BambuConnection, PushallGate
from projects import PROJECT_COLORS

NOW = 1_800_000_000.0
CANCEL = 50348044  # 0300_400C


class Quiet(BambuConnection):
    """A connection whose reports come from the test, not a network."""

    def start(self):
        self.state = 'online'

    def stop(self):
        self.stopping.set()


class RecorderCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root / 'data', self.root / 'library')
        self.c = self.app.test_client()
        self.h = {'X-Forma-Request': '1'}
        self.now = NOW
        self.monitor = self.app.extensions['printer_monitor']
        self.recorder = self.app.extensions['print_recorder']
        self.alerts = self.app.extensions['alerts']
        self.recorder.clock = lambda: self.now
        self.sent = []
        self.alerts.wants = lambda event: self.alerts.settings()['events'][event]
        self.alerts.deliver = lambda alert, photo=None, **k: self.sent.append((alert, photo))
        self.frame = camera_frame(width=160, height=90)
        self.app.extensions['camera_hub'].snapshot = lambda row, kind=None: self.frame
        clock = self

        class Connection(Quiet):
            def __init__(self, printer, client_factory=None):
                super().__init__(printer, client_factory, clock=lambda: clock.now, gate=PushallGate())

        self.connection_class = Connection
        self.monitor.connection_class = Connection
        self.monitor.running = True

    def tearDown(self):
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def printer(self, name='Shelf P1S', serial='01P00A000000001'):
        payload = {
            'name': name,
            'width': 256,
            'depth': 256,
            'height': 256,
            'conn_kind': 'bambu',
            'host': '192.0.2.7',
            'serial': serial,
            'access_code': 'TestCode1',
            'conn_enabled': True,
        }
        r = self.c.post('/api/printers', json=payload, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def report(self, id, **values):
        self.monitor.connections[id].handle_payload(json.dumps({'print': values}).encode())

    def look(self, seconds=5):
        self.now += seconds
        self.recorder.tick()
        self.alerts.drain()

    def run_for(self, id, seconds, step=60, **values):
        """Time passes with the printer reporting as it goes."""
        for _ in range(int(seconds / step)):
            self.now += step
            self.report(id, wifi_signal='-50dBm', **values)
            self.recorder.tick()
            self.alerts.drain()

    def idle(self, id):
        full = copy.deepcopy(P1S_FULL['print'])
        full.update(gcode_state='IDLE', subtask_name='', mc_percent=0, stg_cur=-1)
        self.report(id, **full)
        self.look()

    def start_print(self, id, name='Benchy', **values):
        self.report(
            id, gcode_state='RUNNING', stg_cur=0, subtask_name=name, mc_percent=0, mc_remaining_time=60, **values
        )
        self.look()

    def jobs(self, query=''):
        r = self.c.get('/api/print-jobs' + query)
        self.assertEqual(r.status_code, 200, r.json)
        return r.json['jobs']

    def project(self):
        return self.c.post('/api/projects', json={'name': 'Desk', 'color': PROJECT_COLORS[0]}, headers=self.h).json[
            'id'
        ]

    def plate(self, project, title, **values):
        r = self.c.post(f'/api/projects/{project}/plates', json={'title': title, **values}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def stage(self, plate):
        plates = [p for pr in self.c.get('/api/projects?archived=1').json for p in pr['plates']]
        return next(p['stage'] for p in plates if p['id'] == plate)

    def model(self, title, filename=None):
        r = self.c.post('/api/models', json={'title': title}, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        id = r.json['id']
        if filename:
            self.c.post(
                f'/api/models/{id}/files',
                data={'files': (io.BytesIO(b'solid x\nendsolid x\n'), filename)},
                headers=self.h,
                content_type='multipart/form-data',
            )
        return id


class RecordingTests(RecorderCase):
    def test_a_whole_print(self):
        id = self.printer()
        self.idle(id)
        self.assertEqual(self.jobs(), [])
        self.start_print(id)
        self.run_for(id, 3600, mc_percent=50)
        job = self.jobs()[0]
        self.assertEqual((job['state'], job['name'], job['percent']), ('printing', 'Benchy', 50))
        self.report(id, gcode_state='FINISH', mc_percent=100, mc_remaining_time=0)
        self.look()
        self.look()
        (job,) = self.jobs()
        self.assertEqual((job['state'], job['percent'], job['approx'], job['minutes']), ('success', 100, False, 60))
        self.assertEqual(job['filaments'], [{'name': 'PLA Matte', 'color': '#161616'}])
        self.assertTrue(job['photo'])
        r = self.c.get(f'/api/print-jobs/{job["id"]}/photo')
        self.assertEqual((r.mimetype, r.data), ('image/jpeg', self.frame))
        r.close()
        self.assertEqual(
            [(a['event'], a['title'], a['message']) for a, _ in self.sent],
            [('finished', 'Benchy finished', 'Shelf P1S · 1h')],
        )
        self.assertEqual(self.sent[0][1], self.frame)
        # Sitting at "finished" afterwards records nothing more; printing it again does.
        self.run_for(id, 600)
        self.assertEqual(len(self.jobs()), 1)
        self.start_print(id)
        self.assertEqual([j['state'] for j in self.jobs()], ['printing', 'success'])

    def test_leftovers_from_the_last_print_do_not_split_a_new_one(self):
        id = self.printer()
        self.idle(id)
        self.report(id, gcode_state='PREPARE', subtask_name='Old print', mc_percent=100)
        self.look()
        self.report(id, gcode_state='RUNNING', subtask_name='New print', mc_percent=0, task_id='77')
        self.look()
        self.run_for(id, 600, mc_percent=10)
        (job,) = self.jobs()
        self.assertEqual(
            (job['name'], job['percent'], job['state'], job['approx']), ('New print', 10, 'printing', False)
        )

    def test_failed_and_cancelled_are_told_apart(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id, 'Vase')
        self.run_for(id, 300, mc_percent=20)
        self.report(id, gcode_state='FAILED', print_error=0x07008011)
        self.look()
        self.assertEqual(self.jobs()[0]['state'], 'printing')  # Waits a moment for a cancel code.
        self.look()
        self.look()
        job = self.jobs()[0]
        self.assertEqual((job['state'], job['error'], job['percent']), ('failed', '0700_8011', 20))
        self.assertEqual(self.sent[-1][0]['title'], 'Vase failed')
        self.assertIn('Stopped at 20%', self.sent[-1][0]['message'])
        # The cancel code shows for two seconds, between looks, and is still caught.
        self.start_print(id, 'Lamp', print_error=0)
        self.run_for(id, 300, mc_percent=30)
        self.report(id, print_error=CANCEL)
        self.report(id, print_error=0)
        self.report(id, gcode_state='FAILED')
        self.look()
        self.assertEqual(self.jobs()[0]['state'], 'cancelled')
        self.assertEqual(len(self.sent), 1)  # You cancelled it yourself: no alert.

    def test_back_to_idle_between_looks(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.report(id, gcode_state='FINISH')
        self.report(id, gcode_state='IDLE')
        self.look()
        self.assertEqual(self.jobs()[0]['state'], 'success')

    def test_restart_continues_the_same_print(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.run_for(id, 600, mc_percent=40, mc_remaining_time=20)
        # Forma restarts: nothing in memory, a fresh connection, and the print moved on.
        fresh = self.app.extensions['print_recorder'].__class__(
            self.recorder.db,
            self.monitor,
            self.alerts,
            self.recorder.cameras,
            self.recorder.folder,
            self.recorder.filament,
            self.recorder.clock,
        )
        self.recorder = fresh
        full = {**copy.deepcopy(P1S_FULL['print']), 'subtask_name': 'Benchy', 'mc_percent': 60, 'mc_remaining_time': 10}
        self.monitor.connections[id].report = {}
        self.now += 600
        self.report(id, **full)
        self.look()
        (job,) = self.jobs()
        self.assertEqual((job['state'], job['percent'], job['approx']), ('printing', 60, False))
        # Down for the ending: closed later, at the time the printer had promised.
        self.now += 7200
        self.monitor.connections[id].report = {}
        self.report(id, **{**full, 'gcode_state': 'FINISH', 'mc_percent': 100})
        self.look()
        (job,) = self.jobs()
        self.assertEqual((job['state'], job['approx']), ('success', True))
        self.assertAlmostEqual(job['minutes'], 30, delta=2)
        self.assertFalse(job['photo'])  # Two hours late: the plate may be empty by now.
        self.assertEqual(self.sent[-1][0]['title'], 'Benchy finished')

    def test_another_print_while_away(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id, 'First')
        self.run_for(id, 600, mc_percent=40)
        self.now += 9000
        self.report(id, gcode_state='RUNNING', subtask_name='Second', mc_percent=70)
        self.look()
        self.assertEqual([(j['name'], j['state']) for j in self.jobs()], [('Second', 'printing'), ('First', 'unknown')])
        self.assertTrue(self.jobs()[0]['approx'])
        self.now += 9000
        self.report(id, gcode_state='FINISH', subtask_name='Third')
        self.look()
        # A different print's ending says nothing about how this one went.
        self.assertEqual([j['state'] for j in self.jobs()], ['unknown', 'unknown'])
        self.assertEqual(self.sent, [])

    def test_same_file_twice_across_a_gap(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.run_for(id, 600, mc_percent=80)
        self.now += 7200
        self.report(id, gcode_state='RUNNING', mc_percent=5)
        self.look()
        self.assertEqual([j['state'] for j in self.jobs()], ['printing', 'unknown'])

    def test_calibration_stale_and_offline_are_ignored(self):
        id = self.printer()
        self.idle(id)
        self.report(id, gcode_state='RUNNING', subtask_name='auto_cali_for_user_param')
        self.look()
        self.report(id, subtask_name='', gcode_file='/usr/etc/print/auto_cali_for_user.gcode')
        self.look()
        self.assertEqual(self.jobs(), [])
        self.report(id, gcode_state='IDLE')
        self.start_print(id)
        self.look(900)  # No news from the printer: the print stays open rather than ending.
        self.monitor.connections[id].state = 'offline'
        self.look(900)
        self.assertEqual(self.jobs()[0]['state'], 'printing')
        self.look(4 * 86400)
        self.assertEqual(self.jobs()[0]['state'], 'unknown')

    def test_removed_printer_closes_its_print(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.assertEqual(self.c.delete('/api/printers/' + id, headers=self.h).status_code, 200)
        self.look()
        (job,) = self.jobs()
        self.assertEqual((job['state'], job['printer_id'], job['printer_name']), ('unknown', None, 'Shelf P1S'))

    def test_dual_nozzle_records_only_the_nozzle_in_use(self):
        id = self.printer('H2D', '09400A000000001')
        self.report(id, **copy.deepcopy(H2D_REPORT['print']))
        self.look()
        self.look()
        (job,) = self.jobs()
        self.assertTrue(job['approx'])
        self.assertEqual(job['filaments'], [{'name': 'PETG', 'color': '#CF5A94'}])

    def test_quiet_progress_does_not_write_every_look(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.look()
        before = self.recorder.written
        stamp = next(iter(before.values()))[0]
        self.look()
        self.look()
        self.assertEqual(next(iter(self.recorder.written.values()))[0], stamp)


class BoardTests(RecorderCase):
    def test_plate_follows_the_print(self):
        id = self.printer()
        model = self.model('Desk lamp')
        project = self.project()
        plate = self.plate(project, 'Lamp base', model_id=model, stage='Queued')
        other = self.plate(project, 'Lamp shade', stage='Queued')
        self.idle(id)
        self.start_print(id, 'lamp_base.gcode.3mf')
        self.assertEqual((self.stage(plate), self.stage(other)), ('Printing', 'Queued'))
        self.run_for(id, 600, mc_percent=50)
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual(self.stage(plate), 'Done')
        (job,) = self.jobs()
        self.assertEqual(
            (job['plate_title'], job['project_name'], job['model_title']), ('Lamp base', 'Desk', 'Desk lamp')
        )
        # The model page gets the entry too, with its picture.
        (log,) = self.c.get(f'/api/models/{model}/prints').json
        self.assertEqual(
            (log['result'], log['printer_name'], log['job_id'], log['job_photo']),
            ('Success', 'Shelf P1S', job['id'], 1),
        )
        self.assertIn('Recorded automatically · 10m', log['notes'])

    def test_failed_cancelled_and_hand_moved(self):
        id = self.printer()
        project = self.project()
        self.idle(id)
        for title, finish, expected in (
            ('One', {'gcode_state': 'FAILED'}, 'Failed'),
            ('Two', {'gcode_state': 'FAILED', 'print_error': CANCEL}, 'Ready'),
        ):
            plate = self.plate(project, title, stage='Ready')
            self.start_print(id, title, print_error=0)
            self.assertEqual(self.stage(plate), 'Printing')
            self.report(id, **finish)
            for _ in range(4):
                self.look()
            self.assertEqual(self.stage(plate), expected)
        plate = self.plate(project, 'Three', stage='Ready')
        self.start_print(id, 'Three', print_error=0)
        self.c.patch('/api/plates/' + plate, json={'stage': 'Backlog'}, headers=self.h)
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual(self.stage(plate), 'Backlog')  # The owner's move wins.

    def test_never_guesses(self):
        id, other = self.printer(), self.printer('H2S', '09300A000000001')
        project = self.project()
        first = self.plate(project, 'Gear set plate 1', stage='Ready')
        second = self.plate(project, 'Gear set plate 2', stage='Ready')
        elsewhere = self.plate(project, 'Hook', stage='Ready', printer_id=other)
        self.idle(id)
        self.start_print(id, 'Gear set')
        self.assertEqual((self.stage(first), self.stage(second)), ('Ready', 'Ready'))
        self.report(id, gcode_state='FINISH')
        self.look()
        self.start_print(id, 'Gear set_plate_2')
        self.assertEqual((self.stage(first), self.stage(second)), ('Ready', 'Printing'))
        self.report(id, gcode_state='FINISH')
        self.look()
        self.start_print(id, 'Hook')
        self.assertEqual(self.stage(elsewhere), 'Ready')

    def test_a_plate_just_put_on_the_printer_matches_without_a_name(self):
        id = self.printer()
        project = self.project()
        with self.recorder.db() as c:
            old = self.plate(project, 'Forgotten', stage='Printing', printer_id=id)
            c.execute("UPDATE plates SET updated_at='2020-01-01T00:00:00+00:00' WHERE id=?", (old,))
        self.idle(id)
        self.start_print(id, 'MW download 8841')
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual(self.stage(old), 'Printing')
        # Real time stamps the plate, so move the test clock to match it.
        self.now = __import__('time').time()
        plate = self.plate(project, 'Drawer', stage='Printing', printer_id=id)
        self.start_print(id, 'MW download 9912')
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual((self.stage(plate), self.stage(old)), ('Done', 'Printing'))

    def test_copies_are_used_one_at_a_time_and_can_be_switched_off(self):
        id = self.printer()
        project = self.project()
        plates = [self.plate(project, 'Hook', stage='Ready') for _ in range(2)]
        self.idle(id)
        self.start_print(id, 'Hook')
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual([self.stage(p) for p in plates], ['Done', 'Ready'])
        self.c.patch('/api/alerts', json={'auto_board': False}, headers=self.h)
        self.start_print(id, 'Hook')
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual([self.stage(p) for p in plates], ['Done', 'Ready'])

    def test_names(self):
        self.assertEqual(plain_name('/cache/Lamp_Base.gcode.3mf'), 'lamp base')
        self.assertEqual(plain_name('Gear set_plate_2.3mf', plate=False), 'gear set')
        self.assertEqual(plain_name('Plate 2', plate=False), 'plate 2')
        self.assertEqual([duration(m) for m in (0, 59, 60, 135)], ['0m', '59m', '1h', '2h 15m'])
        with self.recorder.db() as c:
            self.assertIsNone(find_plate(c, 'x', '', {}))


class PrinterAlertTests(RecorderCase):
    def events(self):
        return [a['event'] for a, _ in self.sent]

    def test_pause_alerts_once_with_the_reason(self):
        id = self.printer()
        self.idle(id)
        self.start_print(id)
        self.run_for(id, 300, mc_percent=25)
        self.report(id, gcode_state='PAUSE', stg_cur=6, hms=[{'attr': 0x07000300, 'code': 0x00020001}])
        self.look()
        self.assertEqual(self.sent, [])  # Seen once: could be a flicker.
        self.run_for(id, 600)
        self.assertEqual(self.events(), ['paused'])
        alert = self.sent[0][0]
        self.assertEqual(alert['title'], 'Benchy is paused')
        self.assertIn('Paused: filament ran out · 25% done · AMS message 0700_0300_0002_0001', alert['message'])
        self.assertTrue(alert['url'].startswith('https://wiki.bambulab.com/'))
        self.assertEqual(self.jobs()[0]['state'], 'paused')
        self.report(id, gcode_state='RUNNING', stg_cur=0, hms=[])
        self.run_for(id, 120)
        self.report(id, gcode_state='PAUSE', stg_cur=16)
        self.run_for(id, 120)
        self.assertEqual(self.events(), ['paused', 'paused'])
        self.assertFalse(any(j['photo'] for j in self.jobs()))  # Alert pictures are not kept.

    def test_serious_messages_alert_and_harmless_ones_never_do(self):
        id = self.printer()
        attr, code = (int(REJECTED_COMMAND_HMS.replace('_', '')[i : i + 8], 16) for i in (0, 8))
        self.idle(id)
        self.report(id, hms=[{'attr': attr, 'code': code}, {'attr': 0x0C000300, 'code': 0x00030008}])
        self.run_for(id, 300)
        self.assertEqual(self.sent, [])
        self.report(id, hms=[{'attr': 0x03000100, 'code': 0x00010001}])
        self.run_for(id, 300)
        self.assertEqual(self.events(), ['error'])
        self.assertEqual(self.sent[0][0]['title'], 'Shelf P1S needs attention')
        # Coming and going within the hour is one alert, not many.
        self.report(id, hms=[])
        self.look()
        self.report(id, hms=[{'attr': 0x03000100, 'code': 0x00010001}])
        self.run_for(id, 300)
        self.assertEqual(self.events(), ['error'])

    def test_what_was_there_at_startup_is_not_news(self):
        id = self.printer()
        full = copy.deepcopy(P1S_FULL['print'])
        self.report(id, **{**full, 'gcode_state': 'IDLE', 'hms': [{'attr': 0x03000100, 'code': 0x00010001}]})
        self.look()
        self.run_for(id, 300)
        self.assertEqual(self.sent, [])

    def test_choices_and_camera_trouble(self):
        id = self.printer()
        self.c.patch('/api/alerts', json={'events': {'finished': False}}, headers=self.h)
        self.idle(id)
        self.start_print(id)
        self.report(id, gcode_state='FINISH')
        self.look()
        self.assertEqual(self.sent, [])
        self.assertTrue(self.jobs()[0]['photo'])  # History keeps its picture either way.

        def broken(row, kind=None):
            raise RuntimeError('camera off')

        self.app.extensions['camera_hub'].snapshot = broken
        self.start_print(id, 'Two')
        self.report(id, gcode_state='FAILED')
        for _ in range(4):
            self.look()
        self.assertEqual([(a['event'], photo) for a, photo in self.sent], [('failed', None)])


class HistoryApiTests(RecorderCase):
    def finished(self, id, name='Benchy', state='FINISH'):
        self.start_print(id, name, print_error=0)
        self.run_for(id, 600, mc_percent=50)
        self.report(id, gcode_state=state)
        for _ in range(4):
            self.look()

    def test_list_filters_totals_and_paging(self):
        self.now = __import__('time').time() - 7200
        a, b = self.printer(), self.printer('H2S', '09300A000000001')
        self.idle(a)
        self.idle(b)
        self.finished(a, 'One')
        self.finished(a, 'Two', 'FAILED')
        self.finished(b, 'Three')
        r = self.c.get('/api/print-jobs?days=30').json
        self.assertEqual([j['name'] for j in r['jobs']], ['Three', 'Two', 'One'])
        s = r['summary']
        self.assertEqual((s['prints'], s['success'], s['failed'], s['success_rate']), (3, 2, 1, 67))
        self.assertAlmostEqual(s['minutes'], 30, delta=2)
        for hidden in ('task', 'log_id'):
            self.assertNotIn(hidden, r['jobs'][0])
        self.assertEqual([j['name'] for j in self.jobs('?printer=' + a + '&result=failed')], ['Two'])
        self.assertEqual(self.jobs('?result=open'), [])
        page = self.c.get('/api/print-jobs?limit=2').json
        self.assertEqual((len(page['jobs']), page['more']), (2, True))
        page = self.c.get('/api/print-jobs?limit=2&offset=2').json
        self.assertEqual(([j['name'] for j in page['jobs']], page['more']), (['One'], False))
        for bad in ('?days=0', '?days=x', '?result=maybe'):
            self.assertEqual(self.c.get('/api/print-jobs' + bad).status_code, 400, bad)
        self.assertIsNone(self.c.get('/api/print-jobs?printer=none').json['summary']['success_rate'])

    def test_correcting_and_removing(self):
        id = self.printer()
        model = self.model('Boat', 'boat_v2.stl')
        self.idle(id)
        self.start_print(id, 'Boat v2')
        job = self.jobs()[0]
        self.assertEqual(job['model_id'], model)  # Found by its file name.
        path = '/api/print-jobs/' + job['id']
        self.assertEqual(self.c.patch(path, json={'state': 'failed'}, headers=self.h).status_code, 400)
        self.assertEqual(self.c.delete(path, headers=self.h).status_code, 400)
        self.report(id, gcode_state='FINISH')
        self.look()
        prints = f'/api/models/{model}/prints'
        self.assertEqual([p['result'] for p in self.c.get(prints).json], ['Success'])
        r = self.c.patch(path, json={'state': 'failed', 'notes': 'Lifted at the corner'}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        (log,) = self.c.get(prints).json
        self.assertEqual(log['result'], 'Failed')
        self.assertIn('Lifted at the corner', log['notes'])
        self.c.patch(path, json={'model_id': None}, headers=self.h)
        self.assertEqual(self.c.get(prints).json, [])
        for bad in ({'state': 'printing'}, {'model_id': 'nope'}, {'notes': 5}, ['x']):
            self.assertEqual(self.c.patch(path, json=bad, headers=self.h).status_code, 400, bad)
        self.c.patch(path, json={'model_id': model}, headers=self.h)
        photo = self.root / 'data' / 'print-photos' / (job['id'] + '.jpg')
        self.assertTrue(photo.exists())
        with zipfile.ZipFile(io.BytesIO(self.c.get('/api/backup').data)) as z:
            self.assertIn('print-photos/' + photo.name, z.namelist())
        self.assertEqual(self.c.delete(path, headers=self.h).status_code, 200)
        self.assertFalse(photo.exists())
        self.assertEqual((self.jobs(), self.c.get(prints).json), ([], []))
        self.assertEqual(self.c.get(path + '/photo').status_code, 404)
        self.assertEqual(self.c.delete(path, headers=self.h).status_code, 404)

    def test_deleting_a_model_or_project_keeps_the_history(self):
        id = self.printer()
        model = self.model('Boat')
        project = self.project()
        self.plate(project, 'Boat', model_id=model, stage='Ready')
        self.idle(id)
        self.finished(id, 'Boat')
        self.c.delete('/api/models/' + model, headers=self.h)
        self.c.delete('/api/projects/' + project, headers=self.h)
        (job,) = self.jobs()
        self.assertEqual((job['name'], job['model_id'], job['plate_id']), ('Boat', None, None))

    def test_pages_load_the_app(self):
        for path in ('/history', '/projects'):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(b'/static/history.js', r.data)
            r.close()

    def test_a_reconnect_too_soon_still_asks_for_a_full_report_later(self):
        clock = [0.0]
        gate = PushallGate(clock=lambda: clock[0])
        conn = BambuConnection({'id': 'x', 'host': 'h', 'serial': 'S1', 'access_code': 'c'}, gate=gate)

        class Client:
            sent = 0

            def subscribe(self, *a, **k):
                pass

            def publish(self, *a, **k):
                self.sent += 1

        client = Client()
        conn.on_connect(client, None, {}, 0)
        self.assertFalse(conn.needs_report)
        conn.on_connect(client, None, {}, 0)
        self.assertEqual((client.sent, conn.needs_report), (1, True))

    def test_thread_starts_once_and_survives_errors(self):
        logged, done = [], threading.Event()

        def boom():
            done.set()
            raise RuntimeError('x')

        import print_history

        self.recorder.tick, self.recorder.log = boom, logged.append
        old, print_history.POLL_SECONDS = print_history.POLL_SECONDS, 0.01
        try:
            self.recorder.start()
            thread = self.recorder.thread
            self.recorder.start()
            self.assertIs(self.recorder.thread, thread)
            self.assertTrue(done.wait(5))
            __import__('time').sleep(0.1)
            self.recorder.stop()
            thread.join(5)
        finally:
            print_history.POLL_SECONDS = old
        self.assertEqual(logged, ['Print history could not be updated: RuntimeError'])


if __name__ == '__main__':
    unittest.main()
