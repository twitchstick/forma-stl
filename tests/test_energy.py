import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import energy
from app import create_app
from energy import server_address, used_between

HOUR = 3600
TOKEN = 'test-token.for_this-suite'
START = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)
H = {'X-Forma-Request': '1'}


def at(hours):
    return START + timedelta(hours=hours)


class FakeHomeAssistant:
    """Answers like Home Assistant's REST API: a state list and the history of one sensor."""

    def __init__(self):
        self.log = {}  # entity -> [(datetime, state text)]
        self.units = {}
        self.requests = []
        self.status = 200
        self.location = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append((self.command, self.path, self.headers.get('Authorization')))
                status, body = outer.answer(self.path, self.headers.get('Authorization'))
                data = json.dumps(body).encode() if not isinstance(body, bytes) else body
                self.send_response(status)
                if outer.location:
                    self.send_header('Location', outer.location)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.address = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def state(self, entity, value, when):
        facts = {'friendly_name': entity[7:].replace('_', ' ').title()}
        if entity in self.units:
            facts |= {'device_class': 'energy', 'unit_of_measurement': self.units[entity]}
        when = when.isoformat()
        return {'entity_id': entity, 'state': value, 'attributes': facts, 'last_changed': when, 'last_updated': when}

    def answer(self, path, auth):
        if self.status != 200:
            return self.status, {'message': 'no'}
        if auth != 'Bearer ' + TOKEN:
            return 401, b'401: Unauthorized'
        p = urlsplit(path)
        if p.path == '/api/states':
            return 200, [self.state(e, log[-1][1], log[-1][0]) for e, log in self.log.items()]
        query = parse_qs(p.query, keep_blank_values=True)
        [entity] = query['filter_entity_id']
        start = datetime.fromisoformat(unquote(p.path.rsplit('/', 1)[1]))
        end = datetime.fromisoformat(query['end_time'][0])
        log = self.log.get(entity, [])
        before = [r for r in log if r[0] <= start]
        rows = ([(start, before[-1][1])] if before else []) + [r for r in log if start < r[0] < end]
        if not rows:
            return 200, []
        # Only the first row is a whole state when a minimal response is asked for.
        rest = [{'state': value, 'last_changed': when.isoformat()} for when, value in rows[1:]]
        return 200, [[self.state(entity, rows[0][1], rows[0][0]), *rest]]


class MeterTests(unittest.TestCase):
    """100 W, reported every five minutes from an hour before the print to an hour after."""

    def rows(self, **changes):
        rows = {t: 100 + t / HOUR * 0.1 for t in range(0, 3 * HOUR + 1, 300)}
        return sorted((rows | {int(k[1:]): v for k, v in changes.items()}).items())

    def used(self, rows, start=HOUR, end=2 * HOUR):
        result = used_between(rows, start, end)
        return result and (round(result[0], 3), result[1])

    def test_difference_between_start_and_end(self):
        self.assertEqual(self.used(self.rows()), (0.1, False))

    def test_the_end_falls_between_two_readings(self):
        self.assertEqual(self.used([(0, 1.0), (HOUR, 1.0), (1.5 * HOUR, 1.05), (2.5 * HOUR, 1.15)]), (0.1, False))

    def test_an_idle_printer_afterwards_adds_next_to_nothing(self):
        self.assertEqual(self.used([(HOUR, 1.0), (2 * HOUR - 60, 1.1), (12 * HOUR, 1.11)]), (0.1, False))

    def test_a_meter_that_restarts_each_day(self):
        rows = [(t, (t if t < 1.5 * HOUR else t - 1.5 * HOUR) / HOUR * 0.1) for t in range(0, 3 * HOUR, 60)]
        self.assertAlmostEqual(used_between(rows, HOUR, 2 * HOUR)[0], 0.1, delta=0.002)

    def test_false_zero_is_not_a_thousand_kwh(self):
        self.assertEqual(self.used(self.rows(t5400=0.0)), (0.1, False))
        self.assertEqual(self.used(self.rows(t5400=0.0, t5700=0.0)), (0.1, False))

    def test_an_impossible_jump_is_ignored(self):
        rows = [(t, v + (500 if t > 5400 else 0)) for t, v in self.rows()]
        self.assertAlmostEqual(used_between(rows, HOUR, 2 * HOUR)[0], 0.1, delta=0.01)

    def test_small_dips_are_noise(self):
        self.assertEqual(self.used(self.rows(t5400=100.1)), (0.1, False))

    def test_a_plug_that_dropped_out(self):
        self.assertEqual(self.used(self.rows(t5400=None, t5700=None)), (0.1, False))
        gone = [(t, v if t < 5400 else None) for t, v in self.rows()]
        self.assertIsNone(self.used(gone))
        # Back later: its counter kept going, so the print's share is worked out.
        self.assertEqual(self.used([*gone, (5 * HOUR, 100.5)]), (0.1, True))

    def test_nothing_to_go_on(self):
        for rows in ([], [(HOUR, None)], [(HOUR + 60, 5.0), (2 * HOUR, 6.0)], [(0, 5.0)]):
            self.assertIsNone(self.used(rows))


class AddressTests(unittest.TestCase):
    def test_any_copied_page_becomes_the_address(self):
        for given, saved in {
            'http://192.168.1.10:8123/lovelace/0?x=1#y': 'http://192.168.1.10:8123',
            ' https://home.example.com/ ': 'https://home.example.com',
            'http://[fd00::1]:8123': 'http://[fd00::1]:8123',
        }.items():
            self.assertEqual(server_address(given), saved)

    def test_refused(self):
        for bad in (
            '',
            '192.168.1.10:8123',
            'ftp://a',
            'file:///etc/passwd',
            'http://a:b@c',
            'http://a b',
            5,
            'http://a:x',
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                server_address(bad)


class EnergyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app(root / 'data', root / 'library')
        self.c = self.app.test_client()
        self.energy = self.app.extensions['energy']
        self.db = self.energy.db
        self.now = at(3)
        self.energy.clock = lambda: self.now.timestamp()
        self.ha = FakeHomeAssistant()
        with self.db() as c:
            for id in ('p1', 'p2'):
                c.execute('INSERT INTO printers(id,name,width,depth,height) VALUES (?,?,1,1,1)', (id, id.upper()))
        # 100 W, every five minutes, for a day before and two after.
        self.meter('sensor.p1_plug_energy', 'kWh', [(h / 12, 100 + h / 120) for h in range(-288, 577)])
        self.meter('sensor.p2_plug_energy', 'Wh', [(h / 12, 5000 + h * 100 / 12) for h in range(-288, 577)])
        self.ha.log['sensor.p1_plug_power'] = [(at(0), '100')]

    def tearDown(self):
        self.ha.server.shutdown()
        self.ha.server.server_close()
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def meter(self, entity, unit, rows):
        self.ha.units[entity] = unit
        self.ha.log[entity] = [(at(h), v if isinstance(v, str) else f'{v:.4f}') for h, v in rows]

    def job(self, id, start=0, end=1, printer='p1', state='success', approx=0):
        begin, stop = at(start).isoformat(), None if end is None else at(end).isoformat()
        with self.db() as c:
            c.execute(
                'INSERT INTO print_jobs(id,printer_id,printer_name,name,state,started_at,ended_at,last_seen_at,approx) '
                "VALUES (?,?,'P','N',?,?,?,?,?)",
                (id, printer, state, begin, stop, stop or begin, approx),
            )

    def connect(self, **more):
        return self.c.post(
            '/api/energy/connection', json={'address': self.ha.address, 'token': TOKEN, **more}, headers=H
        )

    def save(self, status=200, **p):
        r = self.c.patch('/api/energy', json=p, headers=H)
        self.assertEqual(r.status_code, status, r.data)
        return r.json

    def link(self, printer='p1', watts=None, recent=True, **more):
        plug = {'entity': f'sensor.{printer}_plug_energy', 'watts': watts}
        return self.save(printers={printer: plug}, recent=recent, **more)

    def stored(self):
        with self.db() as c:
            return {r['job_id']: dict(r) for r in c.execute('SELECT * FROM print_energy')}

    # --- Connecting ---

    def test_connecting_lists_only_energy_meters(self):
        r = self.connect()
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual([m['id'] for m in r.json['meters']], ['sensor.p1_plug_energy', 'sensor.p2_plug_energy'])
        self.assertEqual(r.json['meters'][0]['unit'], 'kWh')
        self.assertTrue(r.json['connected'])

    def test_the_token_never_comes_back(self):
        self.connect()
        self.link()
        for path in (
            '/api/energy',
            '/api/energy/meters',
            '/api/stats',
            '/api/print-jobs',
            '/api/export',
            '/api/printers',
        ):
            self.assertNotIn(TOKEN.encode(), self.c.get(path).data, path)

    def test_nothing_is_saved_until_it_works(self):
        for body, words in (
            ({'token': 'wrong'}, 'refused the access token'),
            ({'token': ''}, 'Paste an access token'),
            ({'token': 'two words'}, 'characters'),
            ({'address': 'http://127.0.0.1:1'}, 'Can’t reach'),
            ({'address': 'nonsense'}, 'Enter the address'),
        ):
            r = self.connect(**body)
            self.assertEqual(r.status_code, 400)
            self.assertIn(words, r.json['error'])
            self.assertNotIn(TOKEN, r.json['error'])
        self.assertFalse(self.c.get('/api/energy').json['connected'])

    def test_the_token_goes_to_one_server_only(self):
        self.connect()
        other = FakeHomeAssistant()
        self.addCleanup(other.server.server_close)
        self.addCleanup(other.server.shutdown)
        r = self.connect(address=other.address, token='')
        self.assertIn('Paste an access token', r.json['error'])
        self.ha.status, self.ha.location = 302, other.address + '/api/states'
        self.assertIn('redirects', self.connect().json['error'])
        self.assertEqual(other.requests, [])

    def test_something_else_at_that_address(self):
        self.ha.answer = lambda *args: (200, b'<html>')
        self.assertIn('isn’t Home Assistant', self.connect().json['error'])

    def test_disconnecting_forgets_the_token_and_keeps_the_numbers(self):
        self.job('a')
        self.connect()
        self.link(watts=90)
        self.energy.tick()
        r = self.c.delete('/api/energy/connection', headers=H)
        self.assertEqual((r.json['connected'], r.json['address']), (False, ''))
        self.assertEqual((r.json['printers'][0]['entity'], r.json['printers'][0]['watts']), ('', 90))
        self.assertEqual(self.stored()['a']['source'], 'meter')
        with self.db() as c:
            self.assertNotIn(TOKEN, c.execute('SELECT value FROM energy_settings').fetchone()[0])

    # --- Measuring ---

    def test_a_print_is_measured_and_priced(self):
        self.connect()
        self.link(price=0.2)
        self.job('a')
        self.job('b', 0, 2, 'p2')
        self.link('p2')
        self.energy.tick()
        a, b = self.stored()['a'], self.stored()['b']
        self.assertEqual((round(a['kwh'], 3), round(a['cost'], 4), a['source'], a['approx']), (0.1, 0.02, 'meter', 0))
        self.assertEqual(round(b['kwh'], 3), 0.2)  # its meter counts in Wh
        [p] = [p for p in self.c.get('/api/stats').json['prints'] if p['id'] == 'a']
        self.assertEqual((round(p['kwh'], 3), round(p['energy_cost'], 4), p['energy_approx']), (0.1, 0.02, False))
        history = self.c.get('/api/print-jobs?printer=p1').json
        self.assertEqual(round(history['jobs'][0]['energy']['kwh'], 3), 0.1)
        self.assertEqual((history['summary']['kwh'], round(history['summary']['energy_cost'], 3)), (0.1, 0.02))
        self.assertEqual({method for method, *_ in self.ha.requests}, {'GET'})

    def test_waits_for_the_plug_to_report(self):
        self.connect()
        self.link()
        self.job('a', 0, 1)
        self.job('running', 1, None, state='printing')
        self.now = at(1.1)
        self.energy.tick()
        self.assertEqual(self.stored(), {})
        self.now = at(1.2)
        self.energy.tick()
        self.assertEqual(list(self.stored()), ['a'])
        asked = len(self.ha.requests)
        self.energy.tick()
        self.assertEqual(len(self.ha.requests), asked)

    def test_older_prints_only_when_asked(self):
        self.job('old')
        self.connect()
        self.link(recent=False)
        self.job('new', 3.1, 4.1)
        self.now = at(5)
        self.energy.tick()
        self.assertEqual({k: v['source'] for k, v in self.stored().items()}, {'old': 'none', 'new': 'meter'})

    def test_prints_from_before_the_history(self):
        for n in range(5):
            self.job(f'old{n}', -500 - n * 10, -499 - n * 10)
        self.job('a')
        self.connect()
        self.link(watts=50)
        asked = len(self.ha.requests)
        self.energy.tick()
        # One empty answer is enough: anything older is gone too.
        self.assertEqual(len(self.ha.requests) - asked, 2)
        old = self.stored()['old3']
        self.assertEqual((old['kwh'], old['source'], old['approx']), (0.05, 'estimate', 1))
        self.assertEqual(self.stored()['a']['source'], 'meter')

    def test_usual_watts_without_home_assistant(self):
        self.job('a', 0, 2)
        self.save(printers={'p1': {'entity': '', 'watts': 150}}, price=0.1)
        self.energy.tick()
        a = self.stored()['a']
        self.assertEqual((a['kwh'], round(a['cost'], 3), a['approx']), (0.3, 0.03, 1))
        self.save(printers={'p1': {'entity': '', 'watts': 300}})
        self.energy.tick()
        self.assertEqual(self.stored()['a']['kwh'], 0.6)

    def test_an_offline_plug_gets_a_day_to_come_back(self):
        self.connect()
        self.link()
        self.job('a')
        full = self.ha.log['sensor.p1_plug_energy']
        self.ha.log['sensor.p1_plug_energy'] = [r for r in full if r[0] < at(0.5)] + [(at(0.5), 'unavailable')]
        self.now = at(1.5)
        self.energy.tick()
        asked = len(self.ha.requests)
        self.now = at(1.6)
        self.energy.tick()  # not asked again straight away
        self.assertEqual((self.stored(), len(self.ha.requests)), ({}, asked))
        self.ha.log['sensor.p1_plug_energy'] += [r for r in full if r[0] >= at(4)]
        self.now = at(4.5)
        self.energy.tick()
        a = self.stored()['a']
        self.assertAlmostEqual(a['kwh'], 0.1, places=2)
        self.assertEqual(a['approx'], 1)

    def test_an_outage_loses_nothing(self):
        self.connect()
        self.link()
        self.job('a')
        self.ha.status = 503
        with self.assertRaises(energy.EnergyError):
            self.energy.tick()
        self.assertEqual(self.stored(), {})
        self.assertIn('error 503', self.c.get('/api/stats').json['energy_problem'])
        self.ha.status = 200
        self.energy.tick()
        self.assertEqual(self.stored()['a']['source'], 'meter')
        self.assertEqual(self.c.get('/api/stats').json['energy_problem'], '')

    def test_a_guessed_ending_makes_an_estimate(self):
        self.connect()
        self.link()
        self.job('a', approx=1)
        self.energy.tick()
        self.assertEqual((self.stored()['a']['source'], self.stored()['a']['approx']), ('meter', 1))

    def test_removing_a_print_or_printer(self):
        self.connect()
        self.link()
        self.job('a')
        self.energy.tick()
        self.assertEqual(self.c.delete('/api/print-jobs/a', headers=H).status_code, 200)
        self.assertEqual(self.stored(), {})
        self.job('b')
        self.energy.tick()
        with self.db() as c:
            c.execute("DELETE FROM printers WHERE id='p1'")
            self.assertEqual(c.execute('SELECT count(*) FROM printer_energy').fetchone()[0], 0)
        self.assertIn('b', self.stored())

    # --- Settings ---

    def test_price_changes(self):
        self.connect()
        self.link()
        self.job('a')
        self.energy.tick()
        self.assertIsNone(self.stored()['a']['cost'])
        cost = lambda: round(self.stored()['a']['cost'], 3)  # noqa: E731
        self.save(price=0.2)
        self.assertEqual(cost(), 0.02)
        self.save(price=0.5)
        self.assertEqual(cost(), 0.02)
        self.save(price=0.5, reprice=True)
        self.assertEqual(cost(), 0.05)

    def test_refused_settings(self):
        self.connect()
        plug = {'entity': 'sensor.p1_plug_energy'}
        for p, words in (
            ({'printers': {'p1': plug, 'p2': plug}}, 'share a plug'),
            ({'printers': {'nope': plug}}, 'no longer in Forma'),
            ({'printers': {'p1': {'entity': 'sensor.p1_plug_power'}}}, 'doesn’t have that sensor'),
            ({'printers': {'p1': {'entity': 'switch.p1_plug'}}}, 'from the list'),
            ({'printers': {'p1': {'entity': 'sensor.a&end_time=1'}}}, 'from the list'),
            ({'printers': {'p1': {'watts': 0}}}, 'watts'),
            ({'printers': {'p1': {'watts': True}}}, 'watts'),
            ({'printers': []}, 'object'),
            ({'price': -1}, 'price'),
            ({'price': '0.2'}, 'price'),
            ({'recent': 'yes'}, 'true or false'),
        ):
            with self.subTest(p):
                self.assertIn(words, self.save(400, **p)['error'])
        self.assertEqual([p['entity'] for p in self.c.get('/api/energy').json['printers']], ['', ''])

    def test_a_plug_can_move_to_another_printer(self):
        self.connect()
        self.link('p1')
        moved = {'p1': {'entity': ''}, 'p2': {'entity': 'sensor.p1_plug_energy'}}
        self.assertEqual([p['entity'] for p in self.save(printers=moved)['printers']], ['', 'sensor.p1_plug_energy'])

    def test_saving_again_needs_no_home_assistant(self):
        self.connect()
        self.link()
        self.ha.status = 500
        self.link(price=0.3)


if __name__ == '__main__':
    unittest.main()
