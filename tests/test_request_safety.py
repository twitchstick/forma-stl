"""What Forma accepts from the network, before and after sign-in."""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app, proxy_options

PASSWORD = 'original-password-123'
HEADERS = {'X-Forma-Request': '1'}


class RequestSafetyTests(unittest.TestCase):
    def start(self, password=PASSWORD, **settings):
        env = patch.dict(os.environ, {'FORMA_USERNAME': 'owner', 'FORMA_PASSWORD': password, **settings})
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = create_app(Path(temp.name) / 'data', Path(temp.name) / 'library')

        def finish():
            app.extensions['collection_schedules'].stop.set()
            app.extensions['collection_schedules'].executor.shutdown(wait=True)
            app.extensions['source_imports'].executor.shutdown(wait=True)
            app.extensions['makerworld_bridge'].photo_jobs.shutdown(wait=True)

        self.addCleanup(finish)
        return app

    def login(self, client, origin=None, base=None):
        return client.post(
            '/api/auth/login',
            json={'username': 'owner', 'password': PASSWORD},
            headers={**HEADERS, **({'Origin': origin} if origin else {})},
            base_url=base,
        )

    def test_large_requests_are_refused_before_sign_in(self):
        client = self.start().test_client()
        for path in ('/api/companion/connect', '/api/auth/login'):
            with self.subTest(path):
                body = b'{"code":"' + b'a' * 20000 + b'"}'
                r = client.post(path, data=body, content_type='application/json', headers=HEADERS)
                self.assertEqual(r.status_code, 413)

    def test_every_kind_of_change_needs_the_request_header(self):
        app = self.start()
        client = app.test_client()
        self.login(client)
        for rule in app.url_map.iter_rules():
            if rule.rule.startswith('/api/companion/'):
                continue
            for method in rule.methods - {'GET', 'HEAD', 'OPTIONS'}:
                url = rule.rule
                for name in rule.arguments:
                    url = url.replace(f'<int:{name}>', '1').replace(f'<{name}>', 'x')
                with self.subTest(method=method, url=url):
                    self.assertEqual(client.open(url, method=method, json={}).status_code, 403)
                    foreign = {**HEADERS, 'Origin': 'https://elsewhere.example'}
                    self.assertEqual(client.open(url, method=method, json={}, headers=foreign).status_code, 403)

    def test_https_sign_in_uses_a_cookie_that_plain_http_never_gets(self):
        client = self.start().test_client()
        # The proxy in front speaks HTTPS and passes the request on as plain HTTP.
        r = self.login(client, 'https://forma.example', 'http://forma.example')
        cookies = r.headers.getlist('Set-Cookie')
        session = next(c for c in cookies if c.startswith('__Host-forma_session='))
        self.assertIn('Secure', session)
        self.assertIn('HttpOnly', session)
        # Browsers only accept a __Host- cookie with this path and without a domain.
        self.assertIn('Path=/', session)
        self.assertNotIn('Domain', session)
        self.assertFalse([c for c in cookies if c.startswith('forma_session=') and 'Max-Age=0' not in c])
        self.assertEqual(client.get('/api/account', base_url='https://forma.example').status_code, 200)
        r = client.post(
            '/api/auth/logout',
            headers={**HEADERS, 'Origin': 'https://forma.example'},
            base_url='https://forma.example',
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(client.get('/api/account', base_url='https://forma.example').status_code, 401)

    def test_http_sign_in_still_works_next_to_https(self):
        client = self.start().test_client()
        self.login(client, 'https://localhost', 'http://localhost')
        cookies = self.login(client, 'http://localhost').headers.getlist('Set-Cookie')
        # A browser would refuse to replace the secure cookie from here, so this one has its own name.
        session = next(c for c in cookies if c.startswith('forma_session='))
        self.assertNotIn('Secure', session)
        self.assertFalse([c for c in cookies if c.startswith('__Host-')])

    def test_without_a_password_only_home_names_are_answered(self):
        client = self.start('', FORMA_ALLOWED_HOSTS='forma.example, prints.example').test_client()
        for host in ('192.168.1.5:8086', '[::1]:8080', 'tower:8086', 'tower.local', 'TOWER.LAN', 'Prints.example'):
            with self.subTest(host):
                self.assertEqual(client.get('/api/models', headers={'Host': host}).status_code, 200)
        for host in ('attacker.example', 'local.attacker.example', '192.168.1.5.attacker.example', 'attacker.example.'):
            with self.subTest(host):
                self.assertEqual(client.get('/api/models', headers={'Host': host}).status_code, 403)
        self.assertEqual(client.get('/health', headers={'Host': 'attacker.example'}).status_code, 200)

    def test_with_a_password_any_name_works(self):
        client = self.start().test_client()
        self.assertEqual(self.login(client, base='http://forma.example').status_code, 200)
        self.assertEqual(client.get('/api/models', base_url='http://forma.example').status_code, 200)

    def test_only_a_named_proxy_is_trusted(self):
        with patch.dict(os.environ, {'FORMA_TRUSTED_PROXY': ''}):
            self.assertEqual(proxy_options(), {})
        with patch.dict(os.environ, {'FORMA_TRUSTED_PROXY': '192.168.1.20'}):
            self.assertEqual(proxy_options()['trusted_proxy'], '192.168.1.20')
        for value in ('*', 'proxy.example'):
            with patch.dict(os.environ, {'FORMA_TRUSTED_PROXY': value}), self.assertRaises(SystemExit):
                proxy_options()

    def test_profile_photo_must_be_an_offered_format(self):
        client = self.start().test_client()
        self.login(client)
        for format, status in (('TIFF', 400), ('BMP', 400), ('PNG', 200)):
            body = io.BytesIO()
            Image.new('RGB', (30, 30)).save(body, format)
            body.seek(0)
            r = client.post('/api/account/avatar', data={'avatar': (body, 'me.png')}, headers=HEADERS)
            self.assertEqual(r.status_code, status, format)


if __name__ == '__main__':
    unittest.main()
