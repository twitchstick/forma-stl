import ast
import copy
import io
import json
import socket
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import printer_camera
import printer_moonraker as pm
from printer_camera import CameraError, moonraker_source
from printer_connections import connection_values
from printer_fixtures import U1_DETAILS, U1_STATUS, camera_frame
from tests.test_file_plates import three_mf
from tests.test_print_history import NOW, RecorderCase

KEY = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'
ROOT = Path(__file__).resolve().parent.parent


def u1(base=U1_STATUS, **changes):
    """A copy of the sample status with some objects' fields replaced."""
    status = copy.deepcopy(base)
    for name, fields in changes.items():
        status.setdefault(name, {}).update(fields)
    return status


class StandIn:
    """A tiny Moonraker on this computer: the U1's answers, without a U1."""

    def __init__(self):
        outer = self
        self.asked, self.woken = [], []
        self.key = None
        self.answers = {
            '/printer/objects/query': {'status': copy.deepcopy(U1_STATUS), 'eventtime': 1.0},
            '/server/files/metadata': dict(U1_DETAILS),
            '/server/history/list': {
                'jobs': [{'job_id': '00002A', 'status': 'in_progress', 'filename': 'Lamp shade.gcode'}]
            },
            '/server/webcams/list': {'webcams': []},
        }
        self.files = {}
        self.status_code = 200

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def send(self, code, body, kind='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.asked.append((self.command, self.path))
                if outer.key and self.headers.get('X-Api-Key') != outer.key:
                    return self.send(401, b'{"error":{"message":"Unauthorized"}}')
                path = urlsplit(self.path).path
                if path == '/websocket':
                    return self.websocket()
                if path in outer.files:
                    return self.send(200, outer.files[path], 'image/jpeg')
                if outer.status_code != 200:
                    return self.send(outer.status_code, b'{}')
                if path in outer.answers:
                    return self.send(200, json.dumps({'result': outer.answers[path]}).encode())
                self.send(404, b'{"error":{"code":404}}')

            def do_POST(self):
                outer.asked.append((self.command, self.path))
                self.send(500, b'{}')

            do_DELETE = do_PUT = do_POST

            def websocket(self):
                self.wfile.write(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n')
                head = self.rfile.read(2)
                mask = self.rfile.read(4)
                body = self.rfile.read(head[1] & 0x7F)
                outer.woken.append(bytes(b ^ mask[i % 4] for i, b in enumerate(body)))
                self.wfile.write(b'\x81\x15{"jsonrpc":"2","id":1}')
                self.close_connection = True

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *args: None  # Forma hangs up early on bad answers.
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def client(self, key=''):
        return pm.Moonraker('127.0.0.1', key, ports=(self.port,), timeout=3)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class StandInCase(unittest.TestCase):
    def setUp(self):
        self.u1 = StandIn()
        self.addCleanup(self.u1.close)

    def connection(self, clock=None, **row):
        row = {'id': 'u1', 'host': '127.0.0.1', 'access_code': '', **row}
        return pm.MoonrakerConnection(row, lambda host, key: self.u1.client(key), clock or time.time)


class ReadOnlyTests(StandInCase):
    def test_the_code_only_sends_get_requests_and_the_one_camera_message(self):
        tree = ast.parse((ROOT / 'printer_moonraker.py').read_text())
        requests, sends = [], []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in ('request', 'putrequest', 'urlopen'):
                    requests.append(node)
                if node.func.attr in ('sendall', 'send', 'sendto', 'sendmsg'):
                    sends.append(ast.unparse(node))
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].args[0].value, 'GET')
        self.assertEqual(len(requests[0].args), 2, 'no request body')
        self.assertEqual(len(sends), 2, 'the WebSocket greeting and its one frame')
        self.assertEqual(json.loads(pm.WAKE_CAMERA)['method'], 'camera.start_monitor')
        self.assertLess(len(pm.WAKE_CAMERA), 126)
        # Every address asked for is one of the reading ones.
        source = (ROOT / 'printer_moonraker.py').read_text()
        for word in ('/printer/print', '/printer/gcode', '/machine/', 'emergency', 'printer.gcode', 'printer.print'):
            self.assertNotIn(word, source)

    def test_a_whole_session_only_reads(self):
        conn = self.connection()
        for _ in range(3):
            conn.poll()
        pm.test_connection('127.0.0.1', client=self.u1.client())
        self.assertEqual({method for method, _ in self.u1.asked}, {'GET'})
        self.assertEqual(
            {urlsplit(path).path for _, path in self.u1.asked},
            {'/printer/objects/query', '/server/files/metadata', '/server/history/list'},
        )
        self.assertEqual(self.u1.woken, [])


class ReadingTests(StandInCase):
    def test_status_query_names_every_object(self):
        self.u1.client().status()
        asked = parse_qs(urlsplit(self.u1.asked[0][1]).query)
        self.assertEqual(set(asked), set(pm.OBJECTS))
        self.assertIn('temperature_sensor cavity', unquote(self.u1.asked[0][1]))

    def test_second_port_is_tried_and_remembered(self):
        client = pm.Moonraker('127.0.0.1', '', ports=(closed_port(), self.u1.port), timeout=3)
        self.assertEqual(client.status()['print_stats']['state'], 'printing')
        self.assertEqual(client.port, self.u1.port)

    def test_problems_are_named_without_secrets(self):
        self.u1.key = KEY
        for key in ('', 'wrong-key'):
            with self.assertRaises(pm.KeyRefused) as caught:
                self.u1.client(key).status()
            self.assertNotIn('wrong', str(caught.exception))
        self.assertTrue(self.u1.client(KEY).status())
        self.u1.key = None
        self.u1.status_code = 503
        with self.assertRaisesRegex(pm.Unreachable, 'starting up'):
            self.u1.client().status()
        self.u1.status_code = 302
        with self.assertRaisesRegex(pm.Unreachable, '302'):
            self.u1.client().status()
        with self.assertRaisesRegex(pm.Unreachable, 'Can’t reach'):
            pm.Moonraker('127.0.0.1', '', ports=(closed_port(),), timeout=1).status()

    def test_odd_answers(self):
        client = self.u1.client()
        for path, body in (('/a', b'<html>'), ('/b', b'[]'), ('/c', b'{"result":5}'), ('/d', b'[' * 200000)):
            self.u1.files[path] = body
            with self.assertRaisesRegex(pm.NotFound, 'not a Snapmaker U1'):
                client.result(path)
        self.u1.files['/big'] = b'x' * (pm.MAX_REPLY + 5)
        with self.assertRaisesRegex(pm.Unreachable, 'more than expected'):
            client.result('/big')

    def test_connection_check(self):
        self.assertEqual(pm.test_connection('h', client=self.u1.client())['result'], 'online')
        self.u1.answers['/printer/objects/query'] = {'status': {'print_stats': {}}}
        self.assertEqual(pm.test_connection('h', client=self.u1.client())['result'], 'no_data')
        self.u1.key = KEY
        self.assertEqual(pm.test_connection('h', client=self.u1.client())['result'], 'auth_failed')
        gone = pm.Moonraker('127.0.0.1', '', ports=(closed_port(),), timeout=1)
        self.assertEqual(pm.test_connection('h', client=gone)['result'], 'unreachable')

    def test_thread_goes_online_and_offline(self):
        conn = self.connection()
        conn.start()
        self.addCleanup(conn.stop)
        for _ in range(100):
            if conn.snapshot()[0]['state'] == 'online' and conn.task:
                break
            time.sleep(0.02)
        connection, status = conn.snapshot()
        self.assertEqual((connection['state'], status['state'], conn.task), ('online', 'RUNNING', '00002A'))
        self.assertEqual(status['job']['total_layers'], 240)


class StatusTests(unittest.TestCase):
    def test_sample(self):
        s = pm.normalise(U1_STATUS, U1_DETAILS, NOW)
        self.assertEqual((s['state'], s['job']['name'], s['job']['percent']), ('RUNNING', 'Lamp shade', 37))
        self.assertEqual(s['job']['remaining_minutes'], 119)  # 11340 s estimated, 4210 s spent
        self.assertEqual([n['label'] for n in s['temperatures']['nozzles']], [f'Toolhead {n}' for n in (1, 2, 3, 4)])
        self.assertEqual((s['active_nozzle'], s['fans']['part_cooling']), (2, 80))
        trays = s['ams']['units'][0]['trays']
        self.assertEqual([t['empty'] for t in trays], [False, False, False, True])
        self.assertEqual((trays[2]['color'], trays[2]['active']), ('#E08A62', True))
        self.assertEqual(s['errors']['hms'][0]['severity'], 'info')

    def test_states(self):
        def state(**stats):
            s = pm.normalise(u1(print_stats=stats), {}, NOW)
            return s['state'], s['state_label']

        self.assertEqual(state(print_duration=0), ('PREPARE', 'Preparing'))
        self.assertEqual(state(state='paused'), ('PAUSE', 'Paused'))
        self.assertEqual(state(state='complete'), ('FINISH', 'Finished'))
        self.assertEqual(state(state='error'), ('FAILED', 'Failed'))
        self.assertEqual(state(state='standby', filename=''), ('IDLE', 'Idle'))
        self.assertEqual(state(state='cancelled'), ('IDLE', 'Cancelled'))
        fault = {'id': 523, 'index': 0, 'code': 38, 'level': 3, 'message': 'Tangled'}
        self.assertEqual(state(state='cancelled', exception=fault), ('FAILED', 'Failed'))

    def test_a_stopped_printer_is_not_printing(self):
        s = pm.normalise(u1(webhooks={'state': 'shutdown', 'state_message': 'MCU lost\nmore'}), {}, NOW)
        self.assertEqual((s['state'], s['errors']['print_error']['text']), ('FAILED', 'MCU lost'))

    def test_calibration_shows_what_it_does_and_is_not_a_print(self):
        s = pm.normalise(
            u1(
                print_stats={'state': 'standby', 'filename': ''},
                machine_state_manager={'main_state': 3, 'action_code': 257},
            ),
            {},
            NOW,
        )
        self.assertEqual((s['state'], s['stage']), ('IDLE', 'Heating the bed'))

    def test_pause_says_why_once(self):
        fault = {'id': 523, 'index': 1, 'code': 0, 'level': 2, 'message': 'Filament ran out'}
        s = pm.normalise(
            u1(print_stats={'state': 'paused', 'exception': fault}, exception_manager={'exceptions': [fault]}), {}, NOW
        )
        self.assertEqual(s['errors']['print_error']['code'], '0002-0523-0001-0000')
        self.assertIn('Toolhead 2: Filament ran out', s['stage'])
        self.assertEqual(s['errors']['hms'], [])

    def test_time_left_without_an_estimate(self):
        s = pm.normalise(u1(virtual_sdcard={'progress': 0.5}, print_stats={'print_duration': 3600.0}), {}, NOW)
        self.assertEqual(s['job']['remaining_minutes'], 60)
        s = pm.normalise(u1(virtual_sdcard={'progress': 0.001}), {}, NOW)
        self.assertIsNone(s['job']['remaining_minutes'])

    def test_bad_data_never_raises(self):
        junk = (
            None,
            5,
            'x',
            [],
            {},
            [None],
            {'state': []},
            float('nan'),
            [[[]]],
            {'exceptions': [5, {'id': 'x'}]},
            True,
        )
        for name in pm.OBJECTS:
            for value in junk:
                s = pm.normalise({**U1_STATUS, name: value}, value, NOW)
                json.dumps(s)
            for field in (pm.OBJECTS[name] or '').split(','):
                for value in junk:
                    json.dumps(pm.normalise(u1(**{name: {field: value}}), {'estimated_time': value}, NOW))
        pm.normalise(None)
        pm.normalise([], [])

    def test_names_and_plate_numbers(self):
        for file, name, number in (
            ('Lamp shade.gcode', 'Lamp shade', None),
            ('jobs/lamp_plate_2.gcode', 'lamp_plate_2', 2),
            ('lamp_plate_12.gcode.3mf', 'lamp_plate_12', 12),
            ('template 4.gcode', 'template 4', None),
            ('', '', None),
        ):
            self.assertEqual((pm.job_name(file), pm.plate_number(file)), (name, number), file)


class ConnectionTests(StandInCase):
    def test_new_print_gets_new_details(self):
        conn = self.connection(clock=lambda: NOW)
        conn.poll()
        self.assertEqual((conn.task, conn.details['layer_count']), ('00002A', 240))
        self.assertAlmostEqual(conn.job_facts()['started'], NOW - 4688.1)
        self.assertEqual(conn.job_facts()['feeding'], {(0, 0), (0, 1), (0, 2)})
        reads = len(self.u1.asked)
        conn.poll()
        self.assertEqual(len(self.u1.asked), reads + 1, 'details are fetched once per print')
        # The same file again: only its clock gives it away.
        stats = self.u1.answers['/printer/objects/query']['status']['print_stats']
        stats.update(total_duration=4.0, print_duration=0.0)
        self.u1.answers['/server/history/list']['jobs'][0]['job_id'] = '00002B'
        conn.poll()
        self.assertEqual(conn.task, '00002B')

    def test_details_that_never_come_are_not_asked_for_forever(self):
        del self.u1.answers['/server/files/metadata']
        conn = self.connection()
        for _ in range(12):
            conn.poll()
        asked = [p for _, p in self.u1.asked if 'metadata' in p]
        self.assertEqual(len(asked), pm.LOOKUPS)

    def end_quietly(self, **job):
        conn = self.connection(clock=lambda: NOW)
        conn.poll()
        self.u1.answers['/printer/objects/query']['status']['print_stats'].update(state='standby', filename='')
        self.u1.answers['/server/history/list']['jobs'][0].update(job)
        conn.poll()
        return conn.last_end[0]

    def test_an_ending_missed_between_two_looks_comes_from_the_printers_history(self):
        self.assertEqual(self.end_quietly(status='completed'), 'FINISH')

    def test_a_missed_cancel(self):
        self.assertEqual(self.end_quietly(status='cancelled'), 'CANCELLED')

    def test_a_missed_error(self):
        self.assertEqual(self.end_quietly(status='klippy_shutdown'), 'FAILED')

    def test_another_prints_history_is_ignored(self):
        self.assertIsNone(self.end_quietly(status='completed', job_id='000099'))

    def test_nothing_current_nothing_recorded(self):
        now = [NOW]
        conn = self.connection(clock=lambda: now[0])
        self.assertIsNone(conn.job_facts())
        conn.poll()
        now[0] += 600
        self.assertIsNone(conn.job_facts())
        self.assertTrue(conn.snapshot()[0]['stale'])


class CameraTests(StandInCase):
    def setUp(self):
        super().setUp()
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)

    def test_ready_made_snapshots(self):
        frame = camera_frame(width=160, height=90)
        self.u1.files['/webcam/snapshot.jpg'] = frame
        self.u1.answers['/server/webcams/list']['webcams'] = [
            {'name': 'screen', 'snapshot_url': f'http://127.0.0.1:{self.u1.port}/screen.jpg'},
            {'name': 'elsewhere', 'snapshot_url': 'http://192.0.2.9/webcam/snapshot.jpg'},
            {'name': 'case', 'snapshot_url': f'http://127.0.0.1:{self.u1.port}/webcam/snapshot.jpg'},
        ]
        client = self.u1.client()
        self.assertEqual(client.camera_path(), ('/webcam/snapshot.jpg', self.u1.port))
        frames = moonraker_source(client, self.stop, pause=0.01)
        self.assertEqual([next(frames), next(frames)], [frame, frame])
        self.assertEqual(self.u1.woken, [])

    def test_factory_firmware_is_woken_and_old_pictures_are_not_shown(self):
        path = '/server/files/camera/monitor.jpg'
        old, new = (camera_frame(name, 160, 90) for name in ('old', 'new'))
        self.u1.files[path] = old
        client = self.u1.client()
        client.camera_path = lambda: None
        client.port = self.u1.port
        wake = client.wake_camera

        def wake_and_refresh():
            self.assertTrue(wake())
            self.u1.files[path] = new

        client.wake_camera = wake_and_refresh
        self.assertEqual(next(moonraker_source(client, self.stop, pause=0.01)), new)
        self.assertEqual(self.u1.woken, [pm.WAKE_CAMERA])

    def test_a_camera_that_stays_silent(self):
        client = self.u1.client()
        client.camera_path = lambda: None
        with unittest.mock.patch.object(printer_camera, 'WAKE_GIVE_UP', 0.05):
            with self.assertRaisesRegex(CameraError, 'not sending new'):
                next(moonraker_source(client, self.stop, pause=0.01))


class U1Case(RecorderCase):
    """The whole way: a U1's reports, the recorder and the project board."""

    def setUp(self):
        super().setUp()
        clock = self

        class Quiet(pm.MoonrakerConnection):
            def __init__(self, printer, client_factory=None):
                super().__init__(printer, clock=lambda: clock.now)

            def start(self):
                pass

        self.monitor.moonraker_class = Quiet

    def add_u1(self, **extra):
        payload = {'name': 'U1', 'width': 270, 'depth': 270, 'height': 270, 'conn_kind': 'moonraker'}
        payload.update(host='192.0.2.8', conn_enabled=True, **extra)
        r = self.c.post('/api/printers', json=payload, headers=self.h)
        self.assertEqual(r.status_code, 201, r.json)
        return r.json['id']

    def tell(self, id, **stats):
        """The printer reports, then the recorder looks."""
        conn = self.monitor.connections[id]
        conn.take(u1(print_stats=stats, virtual_sdcard={'progress': 0.4}))
        self.look()

    def print_file(self, id, filename, end='complete', **stats):
        self.tell(id, state='standby', filename='')
        self.tell(id, state='printing', filename=filename, total_duration=5.0, print_duration=0.0)
        self.tell(id, state='printing', filename=filename, total_duration=900.0, print_duration=800.0)
        self.tell(id, state=end, filename=filename, total_duration=950.0, **stats)
        for _ in range(4):
            self.look()

    def lamp(self, body=None, project=True):
        model = self.c.post('/api/models', json={'title': 'Desk lamp'}, headers=self.h).json['id']
        r = self.c.post(
            f'/api/models/{model}/files', data={'files': (io.BytesIO(body or three_mf()), 'lamp.3mf')}, headers=self.h
        )
        file = r.json['files'][0]['id']
        if project:
            r = self.c.post(f'/api/projects/{self.project()}/file-plates', json={'file_id': file}, headers=self.h)
            self.assertEqual(r.status_code, 201, r.json)
        return model

    def stages(self):
        return {pl['file_plate']: pl['stage'] for pr in self.c.get('/api/projects').json for pl in pr['plates']}

    def test_a_finished_print_is_recorded(self):
        id = self.add_u1()
        self.print_file(id, 'Vase.gcode')
        job = self.jobs()[0]
        self.assertEqual((job['name'], job['state'], job['percent']), ('Vase', 'success', 100))
        self.assertEqual([f['color'] for f in job['filaments']], ['#F1EEE8', '#2E6F62', '#E08A62'])
        self.assertEqual([a['event'] for a, _ in self.sent], ['finished'])

    def test_filament_comes_off_the_spool_on_each_toolhead(self):
        id = self.add_u1()
        self.tell(id, state='standby', filename='')
        ids = []
        for head in (0, 2):
            body = {'material': 'PLA', 'net_grams': 1000, 'printer_id': id, 'slot': f'0:{head}'}
            ids += self.c.post('/api/spools', json=body, headers=self.h).json['ids']
        self.look()
        conn = self.monitor.connections[id]
        # The file's first filament is printed by toolhead 3, its third by toolhead 1.
        task = {**U1_STATUS['print_task_config'], 'extruder_map_table': [2, 1, 0, 3] + [0] * 28}
        for percent, state in ((0.1, 'printing'), (0.5, 'printing'), (0.5, 'cancelled')):
            stats = {'state': state, 'filename': 'Vase.gcode', 'total_duration': 900.0, 'print_duration': 800.0}
            conn.take(u1(print_stats=stats, virtual_sdcard={'progress': percent}, print_task_config=task))
            conn.details = {'filament_weight': [30.004, 0.0, 12.5]}
            self.look()
        for _ in range(4):
            self.look()
        left = {s['id']: s['left_grams'] for s in self.c.get('/api/filament').json['spools']}
        self.assertEqual([left[i] for i in ids], [993.8, 985])
        self.assertEqual([u['grams'] for u in self.jobs()[0]['usage']], [15, 6.25])

    def test_weights_that_make_no_sense_are_left_out(self):
        self.assertIsNone(pm.grams_per_head({}, {}))
        self.assertIsNone(pm.grams_per_head({}, {'filament_weight': 'heavy'}))
        self.assertEqual(pm.grams_per_head({}, {'filament_weight': [5, None, -2, 'nan']}), {'0:0': 5})
        table = {'print_task_config': {'extruder_map_table': [9]}}
        self.assertIsNone(pm.grams_per_head(table, {'filament_weight': [5]}))
        table = {'print_task_config': {'extruder_map_table': [1, 1]}}
        self.assertEqual(pm.grams_per_head(table, {'filament_weight': [5, 2.5]}), {'0:1': 7.5})

    def test_cancelled_and_failed(self):
        id = self.add_u1()
        self.print_file(id, 'Vase.gcode', 'cancelled')
        self.assertEqual(self.jobs()[0]['state'], 'cancelled')
        self.assertEqual(self.sent, [])
        fault = {'id': 523, 'index': 2, 'code': 38, 'level': 3, 'message': 'Filament tangled'}
        self.now += 60
        self.print_file(id, 'Cup.gcode', 'error', exception=fault)
        job = self.jobs()[0]
        self.assertEqual((job['name'], job['state'], job['error']), ('Cup', 'failed', '0003-0523-0002-0038'))

    def test_a_numbered_file_ticks_its_plate(self):
        id = self.add_u1()
        self.lamp()
        self.print_file(id, 'lamp_plate_3.gcode')
        self.assertEqual([n for n, stage in self.stages().items() if stage == 'Done'], [3])
        self.assertEqual(self.jobs()[0]['plate_number'], 3)

    def test_a_file_named_after_its_first_part_ticks_its_plate(self):
        id = self.add_u1()
        model = self.lamp()
        self.print_file(id, 'arm.gcode')
        self.assertEqual([n for n, stage in self.stages().items() if stage == 'Done'], [2])
        job = self.jobs()[0]
        self.assertEqual((job['plate_number'], job['model_id']), (2, model))

    def test_a_part_that_starts_two_plates_ticks_neither(self):
        id = self.add_u1()
        self.lamp()
        self.print_file(id, 'base.gcode')
        self.assertNotIn('Done', self.stages().values())
        self.assertNotIn('Printing', self.stages().values())

    def test_common_part_names_and_other_models_do_not_match(self):
        id = self.add_u1()
        settings = (
            '<config><object id="1"><metadata key="name" value="Body 1"/></object>'
            '<object id="2"><metadata key="name" value="Lid.stl"/></object>'
            '<plate><metadata key="plater_id" value="1"/><model_instance><metadata key="object_id" value="1"/></model_instance></plate>'
            '<plate><metadata key="plater_id" value="2"/><model_instance><metadata key="object_id" value="2"/></model_instance></plate>'
            '</config>'
        )
        self.lamp(three_mf(settings, None, (1, 2)))
        self.print_file(id, 'Body 1.gcode')
        self.model('Lid')  # The library has a model of exactly this name: it is that one.
        self.now += 60
        self.print_file(id, 'Lid.gcode')
        self.assertNotIn('Done', self.stages().values())

    def test_status_page_and_camera(self):
        id = self.add_u1(access_code=KEY)
        self.tell(id)
        shown = self.c.get(f'/api/printers/{id}/status')
        self.assertEqual(shown.json['printer']['status']['job']['name'], 'Lamp shade')
        self.assertEqual(shown.json['printer']['connection']['kind'], 'moonraker')
        for path in ('/api/printers', '/api/printers/status', '/api/export'):
            self.assertNotIn(KEY, self.c.get(path).get_data(as_text=True))
        r = self.c.get(f'/api/printers/{id}/camera.jpg')
        self.assertEqual((r.status_code, r.data), (200, self.frame))

    def test_connection_check_uses_the_right_kind(self):
        asked = []
        self.app.extensions['printer_test_moonraker'] = lambda *a: asked.append(a) or {'result': 'online'}
        self.app.extensions['printer_test_connection'] = lambda *a: self.fail('asked as a Bambu printer')
        body = {'conn_kind': 'moonraker', 'host': '192.0.2.8'}
        self.assertEqual(self.c.post('/api/printers/test', json=body, headers=self.h).status_code, 200)
        # A Bambu access code must not be tried as a U1's key.
        bambu = self.printer()
        self.c.post('/api/printers/test', json={**body, 'id': bambu}, headers=self.h)
        self.assertEqual(asked, [('192.0.2.8', ''), ('192.0.2.8', '')])


class SettingsTests(unittest.TestCase):
    def test_only_an_address_is_needed(self):
        got = connection_values({'conn_kind': 'moonraker', 'host': '192.0.2.8', 'conn_enabled': True})
        self.assertEqual((got['conn_enabled'], got['access_code'], got['serial']), (1, '', ''))
        with self.assertRaisesRegex(ValueError, 'IP address'):
            connection_values({'conn_kind': 'moonraker', 'conn_enabled': True})

    def test_a_code_never_moves_to_another_kind(self):
        bambu = {'conn_kind': 'bambu', 'host': '192.0.2.8', 'serial': '01P00A1', 'access_code': 'Zq81xLm4'}
        self.assertEqual(connection_values({'conn_kind': 'moonraker'}, bambu)['access_code'], '')
        self.assertEqual(connection_values({'conn_kind': 'moonraker', 'access_code': KEY}, bambu)['access_code'], KEY)
        parked = {**bambu, **connection_values({'conn_kind': ''}, bambu)}
        self.assertEqual(parked['access_code'], 'Zq81xLm4')
        self.assertEqual(connection_values({'conn_kind': 'bambu'}, parked)['access_code'], 'Zq81xLm4')
        self.assertEqual(connection_values({'conn_kind': 'moonraker'}, parked)['access_code'], '')


if __name__ == '__main__':
    unittest.main()
