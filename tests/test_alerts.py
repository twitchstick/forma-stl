import base64
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import alerts as alerts_module
from app import create_app

HOOK = 'https://discord.com/api/webhooks/123456789012345678/' + 'TestOnly_abcdefghij-0123456789'
TOKEN = 'tk_testonly0000000000000000000'
JPEG = b'\xff\xd8' + b'picture' * 10
ALERT = {'event': 'failed', 'title': 'Désk lamp failed', 'message': 'P1S · 2h', 'url': 'https://wiki.bambulab.com/x'}


class Service(BaseHTTPRequestHandler):
    """Stands in for Discord and ntfy on this computer; tests never contact the real ones."""

    def handle_any(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        status = self.server.answers.pop(0) if self.server.answers else 200
        self.send_response(status)
        if status == 302:
            self.send_header('Location', '/elsewhere')
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_PUT = do_POST = do_GET = handle_any

    def log_message(self, *args):
        pass


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app(root / 'data', root / 'library')
        self.c = self.app.test_client()
        self.h = {'X-Forma-Request': '1'}
        self.alerts = self.app.extensions['alerts']
        self.alerts.retry_delays = (0, 0)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Service)
        self.server.seen, self.server.answers = [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.extensions['source_imports'].executor.shutdown(wait=True)
        self.app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)
        self.temp.cleanup()

    def save(self, status=200, **values):
        r = self.c.patch('/api/alerts', json=values, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json

    def test_secrets_are_write_only(self):
        self.save(discord_url=HOOK + '?wait=true', ntfy_topic='forma-test', ntfy_token=TOKEN)
        r = self.c.get('/api/alerts')
        self.assertTrue(r.json['has_discord'] and r.json['has_ntfy_token'])
        for path in ('/api/alerts', '/api/export', '/api/printers', '/api/print-jobs'):
            body = self.c.get(path).get_data(as_text=True)
            self.assertNotIn('TestOnly', body)
            self.assertNotIn(TOKEN, body)
        self.assertEqual(self.alerts.settings()['discord_url'], HOOK)
        # Blank keeps, clear removes.
        self.save(discord_url='', ntfy_token='')
        self.assertTrue(self.c.get('/api/alerts').json['has_discord'])
        r = self.save(clear_discord=True, clear_ntfy_token=True)
        self.assertFalse(r['has_discord'] or r['has_ntfy_token'])

    def test_token_never_follows_to_another_server(self):
        self.save(ntfy_topic='forma-test', ntfy_token=TOKEN)
        self.assertFalse(self.save(ntfy_server='https://ntfy.example.net')['has_ntfy_token'])

    def test_validation(self):
        for bad in (
            'http://discord.com/api/webhooks/123456789/abcdefghijk',
            'https://discord.com.example.net/api/webhooks/123456789/abcdefghijk',
            'https://me@discord.com/api/webhooks/123456789/abcdefghijk',
            'https://discord.com/channels/1/2',
            'https://discord.com:99999/api/webhooks/123456789/abcdefghijk',
            'secret words',
            7,
        ):
            self.assertNotIn('secret', json.dumps(self.save(400, discord_url=bad)))
        for bad in ('ftp://x', 'https://', 'https://a:b@ntfy.sh', 'https://ntfy.sh/?x=1', 'https://nt fy.sh'):
            self.save(400, ntfy_server=bad)
        for payload in (
            {'ntfy_topic': 'has space'},
            {'ntfy_topic': 'a/b'},
            {'ntfy_token': 'line\nbreak'},
            {'events': {'other': True}},
            {'events': {'failed': 'yes'}},
            {'photos': 1},
        ):
            self.save(400, **payload)
        self.assertEqual(self.save(ntfy_server='http://192.168.1.5:8080/')['ntfy_server'], 'http://192.168.1.5:8080')

    def test_nothing_is_sent_until_set_up(self):
        self.assertFalse(self.alerts.wants('failed'))
        self.assertEqual(self.alerts.deliver(ALERT, JPEG), {})
        self.assertEqual(self.c.post('/api/alerts/test', headers=self.h).status_code, 400)
        self.save(ntfy_topic='forma-test', events={'finished': False})
        self.assertTrue(self.alerts.wants('failed'))
        self.assertFalse(self.alerts.wants('finished'))

    def test_ntfy_with_and_without_a_picture(self):
        self.save(ntfy_server=self.url, ntfy_topic='forma-test', ntfy_token=TOKEN)
        self.assertEqual(self.alerts.deliver(ALERT, JPEG), {'ntfy': ''})
        method, path, headers, body = self.server.seen[0]
        self.assertEqual((method, path, body), ('PUT', '/forma-test', JPEG))
        encoded = headers['Title']
        self.assertTrue(encoded.isascii() and encoded.startswith('=?UTF-8?B?'))
        self.assertEqual(base64.b64decode(encoded[10:-2]).decode(), ALERT['title'])
        self.assertEqual((headers['Priority'], headers['Filename']), ('4', 'print.jpg'))
        self.assertEqual(headers['Authorization'], 'Bearer ' + TOKEN)
        self.save(photos=False)
        self.alerts.deliver({**ALERT, 'title': 'two\r\nInjected: yes'}, JPEG)
        _, _, headers, body = self.server.seen[1]
        self.assertEqual(body.decode(), ALERT['message'])
        self.assertNotIn('Injected', headers)
        self.assertEqual(headers['Title'], 'two Injected: yes')

    def test_discord_payload_cannot_ping_anyone(self):
        name = {**ALERT, 'title': '@everyone finished'}
        alerts_module.send_discord(self.url + '/hook', name, JPEG)
        alerts_module.send_discord(self.url + '/hook', name)
        first, second = self.server.seen
        self.assertIn('multipart/form-data; boundary=', first[2]['Content-Type'])
        self.assertIn(JPEG, first[3])
        self.assertIn(b'"url": "attachment://print.jpg"', first[3])
        payload = json.loads(second[3])
        self.assertEqual(payload['allowed_mentions'], {'parse': []})
        self.assertNotIn('image', payload['embeds'][0])

    def test_retries_fallback_and_redirects(self):
        self.save(ntfy_server=self.url, ntfy_topic='forma-test', ntfy_token=TOKEN)
        self.server.answers = [503, 429, 200]
        self.assertEqual(self.alerts.deliver(ALERT), {'ntfy': ''})
        self.assertEqual(len(self.server.seen), 3)
        # No attachments on this server: the words still arrive.
        self.server.seen.clear()
        self.server.answers = [400, 200]
        self.assertEqual(self.alerts.deliver(ALERT, JPEG), {'ntfy': ''})
        self.assertEqual([len(s[3]) for s in self.server.seen], [len(JPEG), len(ALERT['message'].encode())])
        # A wrong token is not retried, and a redirect is not followed with the token.
        for answer in (403, 302):
            self.server.seen.clear()
            self.server.answers = [answer]
            error = self.alerts.deliver(ALERT)['ntfy']
            self.assertIn(str(answer), error)
            self.assertEqual(len(self.server.seen), 1)
            self.assertNotIn('forma-test', error)
        self.assertEqual(self.alerts.last['ntfy']['ok'], False)

    def test_test_button_reports_problems_without_secrets(self):
        self.save(ntfy_server='http://127.0.0.1:9', ntfy_topic='forma-secret-topic')
        r = self.c.post('/api/alerts/test', headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertIn('Can’t reach ntfy', r.json['results']['ntfy'])
        self.assertNotIn('forma-secret-topic', r.get_data(as_text=True))
        self.save(ntfy_server=self.url)
        r = self.c.post('/api/alerts/test', headers=self.h)
        self.assertEqual(r.json['results'], {'ntfy': ''})
        self.assertIn('Forma alerts are working', self.server.seen[0][2]['Title'])

    def test_background_sender_survives_a_broken_job(self):
        logged, done = [], threading.Event()
        self.alerts.log = logged.append

        def broken():
            raise RuntimeError(HOOK)

        self.alerts.run(broken)
        self.alerts.run(done.set)
        self.alerts.start()
        self.assertTrue(done.wait(5))
        self.alerts.stopping.set()
        self.alerts.thread.join(5)
        self.assertEqual(logged, ['An alert or print photo failed: RuntimeError'])


if __name__ == '__main__':
    unittest.main()
