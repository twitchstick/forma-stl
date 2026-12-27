import ast
import copy
import json
import random
import socket
import ssl
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from printer_fixtures import H2D_REPORT, H2S_REPORT, P1S_DELTAS, P1S_FULL
from printer_status import (
    PUSHALL_PAYLOAD,
    BambuConnection,
    PrinterMonitor,
    PushallGate,
    merge,
    normalise,
    send_pushall,
    test_connection as check_connection,
)

ROOT = Path(__file__).resolve().parent.parent
NOW = 1_800_000_000.0


class Reason:
    def __init__(self, value):
        self.value = value
        self.is_failure = value != 0


class FakeClient:
    """Stands in for paho's client; records everything sent."""

    published = []

    def __init__(self, reason=0, messages=(), refuse=False):
        self.reason, self.messages, self.refuse = reason, list(messages), refuse
        self.subscribed = []
        self.connected = False

    def username_pw_set(self, user, password):
        self.user, self.password = user, password

    def tls_set_context(self, context):
        self.context = context

    def connect(self, host, port, keepalive=60):
        if self.refuse:
            raise ConnectionRefusedError('refused')
        self.host, self.port = host, port
        self.connected = True
        self.pending_connack = True

    def loop(self, timeout=1.0):
        time.sleep(0.005)
        if self.pending_connack:
            self.pending_connack = False
            self.on_connect(self, None, {}, Reason(self.reason), None)
            return 0 if self.reason == 0 else 7
        if self.reason:
            return 7
        if self.messages:
            self.on_message(self, None, SimpleNamespace(payload=json.dumps(self.messages.pop(0)).encode()))
        return 0

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def publish(self, topic, payload, qos=0):
        FakeClient.published.append((topic, payload))

    def disconnect(self):
        self.connected = False


def make_tls_context():
    """A throwaway self-signed certificate, like the printer's."""
    import subprocess

    folder = tempfile.mkdtemp()
    key, cert = Path(folder) / 'k.pem', Path(folder) / 'c.pem'
    subprocess.run(
        ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', key, '-out', cert, '-days', '1']
        + ['-subj', '/CN=printer'],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context


class FakeBroker:
    """A tiny MQTT 3.1.1 broker over TLS that behaves like a printer, for the real paho client."""

    def __init__(self, code, report):
        self.code, self.report = code, report
        self.published, self.logins = [], []
        self.context = make_tls_context()
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self):
        self.server.close()

    def serve(self):
        while True:
            try:
                raw, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(raw,), daemon=True).start()

    @staticmethod
    def read_packet(s):
        head = s.recv(1)
        if not head:
            return None, b''
        length, shift = 0, 0
        while True:
            b = s.recv(1)[0]
            length |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        body = b''
        while len(body) < length:
            chunk = s.recv(length - len(body))
            if not chunk:
                break
            body += chunk
        return head[0], body

    @staticmethod
    def packet(kind, body):
        length, out = len(body), b''
        while True:
            byte = length & 0x7F
            length >>= 7
            out += bytes([byte | (0x80 if length else 0)])
            if not length:
                return bytes([kind]) + out + body

    @staticmethod
    def string(body, at):
        n = int.from_bytes(body[at : at + 2], 'big')
        return body[at + 2 : at + 2 + n], at + 2 + n

    def client(self, raw):
        try:
            s = self.context.wrap_socket(raw, server_side=True)
        except (OSError, ssl.SSLError):
            return
        try:
            kind, body = self.read_packet(s)
            at = 10  # protocol name, level, flags, keepalive
            flags = body[7]
            _client_id, at = self.string(body, at)
            user, at = self.string(body, at) if flags & 0x80 else (b'', at)
            password, at = self.string(body, at) if flags & 0x40 else (b'', at)
            self.logins.append(user.decode())
            ok = user == b'bblp' and password.decode() == self.code
            s.sendall(bytes([0x20, 2, 0, 0 if ok else 5]))
            if not ok:
                return
            while True:
                kind, body = self.read_packet(s)
                if kind is None:
                    return
                if kind >> 4 == 8:  # SUBSCRIBE
                    topic, _ = self.string(body, 2)
                    s.sendall(bytes([0x90, 3]) + body[:2] + b'\x00')
                    report = json.dumps(self.report).encode()
                    s.sendall(self.packet(0x30, len(topic).to_bytes(2, 'big') + topic + report))
                elif kind >> 4 == 3:  # PUBLISH from the client
                    topic, at = self.string(body, 0)
                    self.published.append((topic.decode(), body[at:]))
                elif kind >> 4 == 12:  # PINGREQ
                    s.sendall(bytes([0xD0, 0]))
                elif kind >> 4 == 14:  # DISCONNECT
                    return
        except (OSError, IndexError, ssl.SSLError):
            return
        finally:
            s.close()


def p1s_state():
    state = {}
    for report in [P1S_FULL, *P1S_DELTAS]:
        merge(state.setdefault('print', {}), copy.deepcopy(report['print']))
    return state


class NormaliseTests(unittest.TestCase):
    def test_p1s_delta_sequence(self):
        state = {}
        merge(state.setdefault('print', {}), copy.deepcopy(P1S_FULL['print']))
        s = normalise(state, NOW, 'p1s')
        self.assertEqual((s['state'], s['state_label'], s['stage']), ('RUNNING', 'Printing', 'Printing'))
        self.assertEqual(s['job']['name'], 'Benchy <fast>')
        self.assertEqual((s['job']['percent'], s['job']['remaining_minutes']), (41, 87))
        expected = datetime.fromtimestamp(NOW + 87 * 60, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.assertEqual(s['job']['eta'], expected)
        self.assertEqual(
            s['temperatures']['nozzles'], [{'index': 0, 'current': 219.6, 'target': 220, 'label': 'Nozzle'}]
        )
        self.assertEqual(s['temperatures']['bed'], {'current': 59.8, 'target': 60})
        self.assertEqual(s['temperatures']['chamber'], {'current': None, 'target': None})  # No P1S sensor.
        self.assertEqual(s['fans'], {'part_cooling': 100, 'aux': 67, 'chamber': 0, 'heatbreak': 100})
        self.assertEqual(s['speed'], {'level': 2, 'name': 'standard', 'percent': 100})
        self.assertEqual(s['wifi_dbm'], -48)
        self.assertEqual(s['lights'], [{'name': 'Chamber light', 'mode': 'on', 'on': True}])
        self.assertEqual(s['nozzles'], [{'index': 0, 'diameter': 0.4, 'type': 'Stainless steel'}])
        self.assertEqual(s['camera'], 'jpeg')
        unit = s['ams']['units'][0]
        self.assertEqual((unit['name'], unit['humidity_level'], unit['temperature']), ('AMS A', 4, 26.1))
        self.assertEqual([t['material'] for t in unit['trays']], ['PLA', 'PLA', 'PETG', None])
        self.assertEqual([t['color'] for t in unit['trays']], ['#F2F2F2', '#161616', '#D9583B', None])
        self.assertEqual([t['remaining'] for t in unit['trays']], [80, 35, None, None])
        self.assertEqual([t['active'] for t in unit['trays']], [False, True, False, False])
        self.assertTrue(unit['trays'][3]['empty'])
        self.assertEqual(s['ams']['active_tray'], {'unit': 0, 'tray': 1})
        self.assertEqual(s['ams']['external']['material'], 'TPU')
        self.assertEqual(s['ams']['external']['color'], '#3D86C9')
        self.assertIsNone(s['errors']['print_error'])
        # Deltas only change what they carry.
        merge(state['print'], copy.deepcopy(P1S_DELTAS[0]['print']))
        merge(state['print'], copy.deepcopy(P1S_DELTAS[1]['print']))
        s = normalise(state, NOW, 'p1s')
        self.assertEqual(s['temperatures']['nozzles'][0]['current'], 220.1)
        self.assertEqual((s['job']['percent'], s['job']['layer'], s['job']['total_layers']), (42, 126, 300))
        self.assertEqual(s['job']['remaining_minutes'], 84)
        self.assertEqual(s['temperatures']['bed']['current'], 59.8)
        self.assertEqual(len(s['ams']['units'][0]['trays']), 4)
        merge(state['print'], copy.deepcopy(P1S_DELTAS[2]['print']))
        s = normalise(state, NOW, 'p1s')
        self.assertEqual((s['state_label'], s['stage']), ('Paused', 'Paused: filament ran out'))
        self.assertEqual(
            s['errors']['print_error'], {'code': '0700_8011', 'text': 'The printer reported print error 0700_8011.'}
        )
        hms = s['errors']['hms'][0]
        self.assertEqual(hms['code'], '0700_0300_0002_0001')
        self.assertEqual((hms['module'], hms['severity']), ('AMS', 'serious'))
        self.assertEqual(hms['url'], 'https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/0700_0300_0002_0001')

    def test_h2d_dual_nozzle_device_report(self):
        s = normalise(copy.deepcopy(H2D_REPORT), NOW, 'h2d')
        self.assertEqual(
            s['temperatures']['nozzles'],
            [
                {'index': 0, 'current': 250, 'target': 250, 'label': 'Right nozzle'},
                {'index': 1, 'current': 158, 'target': 220, 'label': 'Left nozzle'},
            ],
        )
        self.assertEqual(s['temperatures']['bed'], {'current': 85, 'target': 90})
        self.assertEqual(s['temperatures']['chamber'], {'current': 38, 'target': 0})
        self.assertEqual(s['active_nozzle'], 1)
        self.assertEqual(
            s['nozzles'],
            [
                {'index': 0, 'diameter': 0.4, 'type': 'Hardened steel'},
                {'index': 1, 'diameter': 0.6, 'type': 'Hardened steel, high flow'},
            ],
        )
        self.assertEqual(s['camera'], 'rtsp')
        self.assertEqual(s['speed']['name'], 'sport')
        self.assertEqual([u['name'] for u in s['ams']['units']], ['AMS A', 'AMS B'])
        self.assertEqual(s['ams']['units'][0]['humidity_percent'], 18)
        # Each extruder's loaded slot is marked.
        active = [(t['unit'], t['id']) for u in s['ams']['units'] for t in u['trays'] if t['active']]
        self.assertEqual(active, [(0, 1), (1, 2)])
        self.assertIsNone(s['ams']['external']['color'])
        self.assertTrue(s['ams']['external']['empty'])
        self.assertEqual(s['errors']['hms'][0]['module'], 'Camera and AI monitoring')
        # Classic flat fields are used when the device block is missing.
        flat = copy.deepcopy(H2D_REPORT)
        del flat['print']['device']
        flat['print'].update(nozzle_temper=201, nozzle_target_temper=205, bed_temper=55, bed_target_temper=55)
        s = normalise(flat, NOW, 'h2d')
        self.assertEqual(s['temperatures']['nozzles'], [{'index': 0, 'current': 201, 'target': 205, 'label': 'Nozzle'}])
        self.assertEqual(s['temperatures']['bed'], {'current': 55, 'target': 55})
        # The device block wins when both exist.
        both = copy.deepcopy(H2D_REPORT)
        both['print'].update(bed_temper=10, bed_target_temper=10)
        self.assertEqual(normalise(both, NOW, 'h2d')['temperatures']['bed']['current'], 85)

    def test_h2s_idle(self):
        s = normalise(copy.deepcopy(H2S_REPORT), NOW, 'h2s')
        self.assertEqual((s['state'], s['stage'], s['job']['eta']), ('IDLE', None, None))
        self.assertEqual(s['temperatures']['nozzles'][0]['label'], 'Nozzle')
        self.assertIsNone(s['active_nozzle'])

    def test_missing_and_garbage_fields_never_crash(self):
        empty = normalise({}, NOW)
        self.assertIsNone(empty['state'])
        self.assertEqual(empty['temperatures']['nozzles'], [])
        self.assertEqual(empty['ams']['units'], [])
        rng = random.Random(33)
        junk = [None, 'x', '', -1, 1e309, float('nan'), [], {}, [1, 'a', None], {'id': 'q'}, True, 'NaN', 2**40]

        def dicts(value):
            if isinstance(value, dict):
                yield value
                for v in value.values():
                    yield from dicts(v)
            elif isinstance(value, list):
                for v in value:
                    yield from dicts(v)

        for _ in range(600):
            report = copy.deepcopy(rng.choice([P1S_FULL, H2D_REPORT, H2S_REPORT]))
            for _ in range(rng.randint(1, 8)):
                target = rng.choice([d for d in dicts(report) if d])
                target[rng.choice(sorted(target, key=str))] = copy.deepcopy(rng.choice(junk))
            json.dumps(normalise(report, NOW, rng.choice(['h2d', 'p1s', ''])))
        for value in junk:
            json.dumps(normalise({'print': value}, NOW))
            json.dumps(normalise(value if isinstance(value, dict) else {}, NOW))

    def test_merge_rules(self):
        state = p1s_state()['print']
        # An AMS report replaces trays (an emptied slot loses its old material).
        merge(state, {'ams': {'ams': [{'id': '0', 'humidity': '3', 'tray': [{'id': '0'}]}]}})
        self.assertEqual(state['ams']['ams'][0]['tray'], [{'id': '0'}])
        self.assertEqual(state['ams']['tray_now'], '1')
        # Extruder entries merge by id.
        dev = {'device': {'extruder': {'info': [{'id': 0, 'temp': 1, 'snow': 5}, {'id': 1, 'temp': 2}]}}}
        merge(state, dev)
        merge(state, {'device': {'extruder': {'info': [{'id': 1, 'temp': 9}]}}})
        self.assertEqual(state['device']['extruder']['info'], [{'id': 0, 'temp': 1, 'snow': 5}, {'id': 1, 'temp': 9}])


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        FakeClient.published = []

    def test_only_pushall_is_ever_published_in_the_code(self):
        # Every .publish( call in Forma's Python code: exactly one, in send_pushall, with the constant payload.
        calls = []
        for path in ROOT.glob('*.py'):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'publish':
                    calls.append((path.name, node))
                if isinstance(node, ast.Attribute) and node.attr in ('publish_multiple', 'single', 'multiple'):
                    self.fail('Unexpected MQTT send helper in ' + path.name)
        self.assertEqual(len(calls), 1, [c[0] for c in calls])
        name, node = calls[0]
        self.assertEqual(name, 'printer_status.py')
        self.assertIsInstance(node.args[1], ast.Name)
        self.assertEqual(node.args[1].id, 'PUSHALL_PAYLOAD')
        source = (ROOT / 'printer_status.py').read_text()
        func = next(
            n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == 'send_pushall'
        )
        self.assertTrue(func.lineno <= node.lineno <= func.end_lineno)
        self.assertEqual(json.loads(PUSHALL_PAYLOAD), {'pushing': {'sequence_id': '0', 'command': 'pushall'}})

    def test_pushall_rate_limit_survives_reconnects(self):
        clock = [0.0]
        gate = PushallGate(clock=lambda: clock[0])
        client = FakeClient()
        self.assertTrue(send_pushall(client, 'SERIAL1', gate))
        clock[0] = 299
        self.assertFalse(send_pushall(client, 'SERIAL1', gate))
        self.assertTrue(send_pushall(client, 'SERIAL2', gate))
        clock[0] = 300
        self.assertTrue(send_pushall(client, 'SERIAL1', gate))
        self.assertEqual(
            FakeClient.published,
            [
                ('device/SERIAL1/request', PUSHALL_PAYLOAD),
                ('device/SERIAL2/request', PUSHALL_PAYLOAD),
                ('device/SERIAL1/request', PUSHALL_PAYLOAD),
            ],
        )

    def run_connection(self, client, until, gate=None, preset='h2s'):
        clients = []

        def factory():
            clients.append(client)
            return client

        conn = BambuConnection(
            {'id': 'p1', 'host': '192.0.2.5', 'serial': 'SER123', 'access_code': 'Code1234', 'preset': preset},
            client_factory=factory,
            gate=gate or PushallGate(),
        )
        conn.start()
        deadline = time.time() + 5
        while time.time() < deadline and not until(conn):
            time.sleep(0.01)
        conn.stop()
        conn.thread.join(5)
        self.assertFalse(conn.thread.is_alive())
        return conn

    def test_connection_merges_reports_and_sends_one_pushall(self):
        client = FakeClient(messages=[P1S_FULL, *P1S_DELTAS[:2], 'not json', ['x']])
        conn = self.run_connection(client, lambda c: c.report.get('print', {}).get('layer_num') == 126)
        self.assertEqual((client.user, client.password, client.port), ('bblp', 'Code1234', 8883))
        self.assertEqual(client.subscribed, ['device/SER123/report'])
        self.assertEqual(FakeClient.published, [('device/SER123/request', PUSHALL_PAYLOAD)])
        connection, status = conn.snapshot()
        self.assertIn(connection['state'], ('online', 'offline'))
        self.assertTrue(connection['updated_at'].endswith('Z'))
        self.assertEqual(status['job']['percent'], 42)
        self.assertEqual(status['temperatures']['nozzles'][0]['current'], 220.1)

    def test_p1_series_is_never_asked_for_pushall(self):
        # P1/A1 authorization firmware rejects pushall in cloud mode and shows HMS 0500_0500_0001_0007.
        client = FakeClient(messages=[P1S_FULL, *P1S_DELTAS[:2]])
        conn = self.run_connection(client, lambda c: c.report.get('print', {}).get('layer_num') == 126, preset='p1s')
        self.assertEqual(FakeClient.published, [])
        self.assertFalse(conn.pushall_ok)

    def test_printer_rejecting_commands_is_not_asked_again(self):
        conn = BambuConnection(
            {'id': 'p1', 'host': '192.0.2.5', 'serial': 'SER123', 'access_code': 'Code1234', 'preset': 'h2d'}
        )
        self.assertTrue(conn.pushall_ok)
        conn.handle_payload(json.dumps({'print': {'hms': [{'attr': 0x05000500, 'code': 0x00010007}]}}).encode())
        self.assertFalse(conn.pushall_ok)

    def test_p1s_placeholder_chamber_temperature_is_hidden(self):
        report = {'print': {'chamber_temper': 5, 'nozzle_temper': 21}}
        self.assertIsNone(normalise(report, NOW, 'p1s')['temperatures']['chamber']['current'])
        self.assertEqual(normalise(report, NOW, 'x1c')['temperatures']['chamber']['current'], 5)

    def test_wrong_access_code_reports_auth_failed(self):
        conn = self.run_connection(FakeClient(reason=5), lambda c: c.state == 'auth_failed')
        self.assertEqual(conn.snapshot()[0]['state'], 'auth_failed')
        self.assertNotIn('Code1234', conn.snapshot()[0]['error'])
        self.assertEqual(FakeClient.published, [])

    def test_unreachable_printer_goes_offline(self):
        conn = self.run_connection(FakeClient(refuse=True), lambda c: c.state == 'offline')
        self.assertEqual(conn.state, 'offline')
        self.assertIn('192.0.2.5', conn.error)

    def test_test_connection_results(self):
        gate = PushallGate()
        ok = check_connection('192.0.2.5', 'SER', 'Code1234', lambda: FakeClient(messages=[P1S_FULL]), 2, gate)
        self.assertEqual(ok['result'], 'online')
        self.assertEqual(
            check_connection('192.0.2.5', 'SER', 'Code1234', lambda: FakeClient(reason=4), 2, gate)['result'],
            'auth_failed',
        )
        self.assertEqual(
            check_connection('192.0.2.5', 'SER', 'Code1234', lambda: FakeClient(refuse=True), 2, gate)['result'],
            'unreachable',
        )
        self.assertEqual(
            check_connection('192.0.2.5', 'SER2', 'Code1234', lambda: FakeClient(), 0.3, gate)['result'], 'no_data'
        )
        # Never more than one pushall per printer, however often the owner tests.
        self.assertEqual(
            FakeClient.published, [('device/SER/request', PUSHALL_PAYLOAD), ('device/SER2/request', PUSHALL_PAYLOAD)]
        )

    def test_real_mqtt_client_against_a_fake_printer(self):
        # The real paho client, real TLS (self-signed, like the printer), a local fake broker.
        broker = FakeBroker('Code1234', P1S_FULL)
        try:
            gate = PushallGate()
            ok = check_connection('127.0.0.1', 'SER123', 'Code1234', timeout=5, gate=gate, port=broker.port)
            self.assertEqual(ok['result'], 'online', ok)
            bad = check_connection('127.0.0.1', 'SER123', 'Wrong999', timeout=5, gate=gate, port=broker.port)
            self.assertEqual(bad['result'], 'auth_failed', bad)
            self.assertNotIn('Wrong999', json.dumps(bad))
            closed = socket.socket()
            closed.bind(('127.0.0.1', 0))
            port = closed.getsockname()[1]
            closed.close()
            down = check_connection('127.0.0.1', 'SER123', 'Code1234', timeout=2, gate=gate, port=port)
            self.assertEqual(down['result'], 'unreachable')
            # A background connection: merges the report, sends nothing but the one pushall.
            conn = BambuConnection(
                {'id': 'p', 'host': '127.0.0.1', 'serial': 'SER9', 'access_code': 'Code1234', 'port': broker.port},
                gate=gate,
            )
            conn.start()
            deadline = time.time() + 5
            while time.time() < deadline and not conn.last_message:
                time.sleep(0.05)
            connection, status = conn.snapshot()
            conn.stop()
            conn.thread.join(5)
            self.assertEqual(connection['state'], 'online')
            self.assertEqual(status['job']['name'], 'Benchy <fast>')
            time.sleep(0.2)
            self.assertEqual(
                broker.published,
                [('device/SER123/request', PUSHALL_PAYLOAD), ('device/SER9/request', PUSHALL_PAYLOAD)],
            )
            self.assertEqual(set(broker.logins), {'bblp'})
        finally:
            broker.close()


class ClientFixtureTests(unittest.TestCase):
    def test_client_fixture_matches_the_server(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            'make_printer_status', ROOT / 'tests/fixtures/make_printer_status.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        saved = json.loads((ROOT / 'tests/fixtures/printer_status.json').read_text())
        self.assertEqual(saved, json.loads(json.dumps(module.build())), 'Run tests/fixtures/make_printer_status.py')


class MonitorTests(unittest.TestCase):
    def test_monitor_follows_printer_changes(self):
        from app import create_app

        with tempfile.TemporaryDirectory() as temp:
            app = create_app(Path(temp) / 'data', Path(temp) / 'library')
            try:
                monitor = app.extensions['printer_monitor']
                # Unit tests never start connections unless asked.
                self.assertFalse(monitor.running)
                started, stopped = [], []

                class Recorder(BambuConnection):
                    def start(self):
                        started.append(self.key())

                    def stop(self):
                        stopped.append(self.key())

                    def snapshot(self):
                        return {'state': 'online', 'error': '', 'updated_at': None, 'stale': False}, None

                monitor.connection_class = Recorder
                c, h = app.test_client(), {'X-Forma-Request': '1'}
                body = {'name': 'P1S', 'width': 1, 'depth': 1, 'height': 1, 'conn_kind': 'bambu'}
                body.update(host='192.0.2.7', serial='SER123', access_code='Code1234', conn_enabled=True)
                id = c.post('/api/printers', json=body, headers=h).json['id']
                self.assertEqual(started, [])
                monitor.start()
                self.assertEqual(started, [('192.0.2.7', 'SER123', 'Code1234', '')])
                self.assertEqual(monitor.status(monitor.rows()[-1])['connection']['state'], 'online')
                c.patch('/api/printers/' + id, json={'name': 'Renamed'}, headers=h)
                self.assertEqual(len(started), 1)
                c.patch('/api/printers/' + id, json={'host': '192.0.2.8'}, headers=h)
                self.assertEqual(started[-1][0], '192.0.2.8')
                self.assertEqual(stopped, [('192.0.2.7', 'SER123', 'Code1234', '')])
                c.patch('/api/printers/' + id, json={'conn_enabled': False}, headers=h)
                self.assertEqual(len(stopped), 2)
                self.assertEqual(monitor.connections, {})
                c.patch('/api/printers/' + id, json={'conn_enabled': True}, headers=h)
                c.delete('/api/printers/' + id, headers=h)
                self.assertEqual(len(stopped), 3)
                monitor.stop()
            finally:
                app.extensions['source_imports'].executor.shutdown(wait=True)
                app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)

    def test_status_without_connection(self):
        monitor = PrinterMonitor(None)
        row = {'id': 'a', 'name': 'U1', 'conn_kind': '', 'conn_enabled': 0, 'access_code': 'Secret99'}
        status = monitor.status(row)
        self.assertEqual(status['connection']['state'], 'not_configured')
        self.assertNotIn('Secret99', json.dumps(status))
        self.assertEqual(monitor.status({**row, 'conn_kind': 'bambu'})['connection']['state'], 'disabled')


if __name__ == '__main__':
    unittest.main()
