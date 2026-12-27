"""Print alerts to Discord and to phones through ntfy.

Nothing is sent until the owner adds a destination. The Discord webhook address and
the ntfy access token work like passwords: they are never returned by the API, never
logged, and never part of an error message.
"""

import base64
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlsplit

from flask import jsonify, request

EVENTS = ('finished', 'failed', 'paused', 'error', 'low', 'spool')
DISCORD_HOSTS = ('discord.com', 'discordapp.com', 'ptb.discord.com', 'canary.discord.com')
DISCORD_PATH = re.compile(r'^/api/(v\d{1,2}/)?webhooks/\d{5,30}/[A-Za-z0-9_-]{10,200}$')
TOPIC = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
TOKEN = re.compile(r'^[\x21-\x7e]{1,200}$')
DEFAULTS = {
    'discord_url': '',
    'ntfy_server': 'https://ntfy.sh',
    'ntfy_topic': '',
    'ntfy_token': '',
    'events': {event: True for event in EVENTS},
    'photos': True,
    'auto_board': True,
}
TIMEOUT = 15
RETRY_DELAYS = (5, 30)
COLORS = {
    'finished': 0x4F9D5D,
    'failed': 0xD9583B,
    'paused': 0xE09A2C,
    'error': 0xD9583B,
    'low': 0xE09A2C,
    'spool': 0x3D86C9,
    'test': 0x3D86C9,
}
TAGS = {
    'finished': 'white_check_mark',
    'failed': 'x',
    'paused': 'warning',
    'error': 'warning',
    'low': 'thread',
    'spool': 'question',
    'test': 'bell',
}


class AlertError(Exception):
    """A delivery problem, worded for the owner. Never contains an address or token."""

    def __init__(self, message, retry=False, status=None):
        super().__init__(message)
        self.retry = retry
        self.status = status


def text_value(value, limit=500):
    if not isinstance(value, str):
        raise ValueError('Use text for this field.')
    value = value.strip()
    if len(value) > limit:
        raise ValueError('That value is too long.')
    return value


def discord_url(value):
    value = text_value(value)
    message = 'Paste the whole Discord webhook address. It starts with https://discord.com/api/webhooks/.'
    try:
        p = urlsplit(value)
        port = p.port
    except ValueError:
        raise ValueError(message) from None
    if p.scheme != 'https' or p.hostname not in DISCORD_HOSTS or port not in (None, 443) or p.username or p.password:
        raise ValueError(message)
    if not DISCORD_PATH.match(p.path):
        raise ValueError(message)
    return 'https://' + p.hostname + p.path


def ntfy_server(value):
    value = text_value(value).rstrip('/') or DEFAULTS['ntfy_server']
    try:
        p = urlsplit(value)
        p.port
    except ValueError:
        raise ValueError('Enter the ntfy server address, such as https://ntfy.sh.') from None
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError('Enter the ntfy server address, such as https://ntfy.sh.')
    if re.search(r'[\x00-\x20\x7f]', value):
        raise ValueError('Enter the ntfy server address without spaces.')
    return value


def ntfy_topic(value):
    value = text_value(value)
    if value and not TOPIC.match(value):
        raise ValueError('Use only letters, numbers, dashes and underscores in the ntfy topic (up to 64).')
    return value


def ntfy_token(value):
    value = text_value(value)
    if not TOKEN.match(value):
        raise ValueError('That ntfy access token has characters a token cannot have.')
    return value


def boolean(value):
    if not isinstance(value, bool):
        raise ValueError('Use true or false.')
    return value


class NoRedirects(urllib.request.HTTPRedirectHandler):
    # Following a redirect could hand the token, or the photo, to another server.
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirects())


def send_request(req, service):
    try:
        with OPENER.open(req, timeout=TIMEOUT) as response:
            response.read(65536)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if status == 429:
            raise AlertError(service + ' asked Forma to slow down.', retry=True, status=status) from None
        if status >= 500:
            raise AlertError(f'{service} had a problem (error {status}).', retry=True, status=status) from None
        hint = ''
        if service == 'Discord' and status in (401, 403, 404):
            hint = ' The webhook may have been deleted; make a new one in Discord.'
        elif status in (401, 403):
            hint = ' Check the topic and access token.'
        raise AlertError(f'{service} refused the alert (error {status}).{hint}', status=status) from None
    except (OSError, ValueError) as exc:
        # URLError is an OSError. Its text can hold the address, so only the kind of error is kept.
        reason = getattr(exc, 'reason', None)
        kind = type(reason).__name__ if isinstance(reason, Exception) else type(exc).__name__
        raise AlertError(f'Can’t reach {service} ({kind}).', retry=True) from None


def header(value):
    """A header value any HTTP library accepts: RFC 2047 when it is not plain ASCII."""
    value = ' '.join(str(value).split())
    if value.isascii():
        return value
    return '=?UTF-8?B?' + base64.b64encode(value.encode()).decode() + '?='


def send_discord(url, alert, photo=None):
    embed = {
        'title': alert['title'][:250],
        'description': alert['message'][:2000],
        'color': COLORS.get(alert['event'], 0),
    }
    if alert.get('url'):
        embed['url'] = alert['url']
    # Job names are not trusted: an "@everyone" in one must not ping a whole server.
    payload = {'username': 'Forma', 'embeds': [embed], 'allowed_mentions': {'parse': []}}
    headers = {'User-Agent': 'Forma/1.0'}
    if photo:
        embed['image'] = {'url': 'attachment://print.jpg'}
        boundary = 'forma' + uuid.uuid4().hex
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
            f'Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="files[0]"; filename="print.jpg"\r\n'
            'Content-Type: image/jpeg\r\n\r\n'
        ).encode() + photo
        body += f'\r\n--{boundary}--\r\n'.encode()
        headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
    else:
        body = json.dumps(payload).encode()
        headers['Content-Type'] = 'application/json'
    send_request(urllib.request.Request(url, data=body, headers=headers, method='POST'), 'Discord')


def send_ntfy(server, topic, token, alert, photo=None):
    headers = {
        'User-Agent': 'Forma/1.0',
        'Title': header(alert['title'][:200]),
        'Priority': '3' if alert['event'] in ('finished', 'test') else '4',
        'Tags': TAGS.get(alert['event'], 'bell'),
    }
    if alert.get('url'):
        headers['Click'] = header(alert['url'])
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if photo:
        # The picture is the body, so the words travel in a header.
        headers['Message'] = header(alert['message'][:1000])
        headers['Filename'] = 'print.jpg'
        body = photo
    else:
        headers['Content-Type'] = 'text/plain; charset=utf-8'
        body = alert['message'][:2000].encode()
    send_request(urllib.request.Request(server + '/' + topic, data=body, headers=headers, method='PUT'), 'ntfy')


class Alerts:
    """Settings plus one background sender, so a slow service never delays print recording."""

    def __init__(self, db):
        self.db = db
        self.queue = queue.Queue(maxsize=100)
        self.stopping = threading.Event()
        self.thread = None
        self.last = {}  # service -> {'ok': bool, 'at': epoch seconds, 'error': str}
        self.retry_delays = RETRY_DELAYS
        self.testing = threading.Lock()
        with db() as c:
            c.execute(
                'CREATE TABLE IF NOT EXISTS alert_settings(id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL)'
            )

    # --- Settings ---

    def settings(self):
        with self.db() as c:
            row = c.execute('SELECT value FROM alert_settings WHERE id=1').fetchone()
        saved = json.loads(row[0]) if row else {}
        result = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
        result['events'] = {**DEFAULTS['events'], **result['events']}
        return result

    def public(self):
        s = self.settings()
        return {
            'has_discord': bool(s['discord_url']),
            'ntfy_server': s['ntfy_server'],
            'ntfy_topic': s['ntfy_topic'],
            'has_ntfy_token': bool(s['ntfy_token']),
            'events': s['events'],
            'photos': s['photos'],
            'auto_board': s['auto_board'],
            'last': self.last,
        }

    def update(self, p):
        if not isinstance(p, dict):
            raise ValueError('Send the alert settings as an object.')
        s = self.settings()
        # Secrets: blank means "keep what is saved", because the page never receives them.
        if p.get('discord_url'):
            s['discord_url'] = discord_url(p['discord_url'])
        elif p.get('clear_discord') is True:
            s['discord_url'] = ''
        if 'ntfy_server' in p:
            server = ntfy_server(p['ntfy_server'])
            if server != s['ntfy_server']:
                s['ntfy_token'] = ''  # A token belongs to one server; never send it to another.
            s['ntfy_server'] = server
        if 'ntfy_topic' in p:
            s['ntfy_topic'] = ntfy_topic(p['ntfy_topic'])
        if p.get('ntfy_token'):
            s['ntfy_token'] = ntfy_token(p['ntfy_token'])
        elif p.get('clear_ntfy_token') is True:
            s['ntfy_token'] = ''
        if 'events' in p:
            if not isinstance(p['events'], dict) or set(p['events']) - set(EVENTS):
                raise ValueError('Choose which alerts to send.')
            s['events'] = {**s['events'], **{k: boolean(v) for k, v in p['events'].items()}}
        for key in ('photos', 'auto_board'):
            if key in p:
                s[key] = boolean(p[key])
        with self.db() as c:
            c.execute(
                'INSERT INTO alert_settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                (json.dumps(s),),
            )

    # --- Sending ---

    def wants(self, event):
        s = self.settings()
        return bool(s['events'].get(event) and (s['discord_url'] or s['ntfy_topic']))

    def deliver(self, alert, photo=None, settings=None, delays=None):
        """Send to every destination. Returns {service: error message or ''}."""
        s = settings or self.settings()
        photo = photo if s['photos'] else None
        senders = []
        if s['discord_url']:
            senders.append(('discord', lambda pic: send_discord(s['discord_url'], alert, pic)))
        if s['ntfy_topic']:
            senders.append(
                ('ntfy', lambda pic: send_ntfy(s['ntfy_server'], s['ntfy_topic'], s['ntfy_token'], alert, pic))
            )
        results = {}
        for service, send in senders:
            error = self.attempt(send, photo, self.retry_delays if delays is None else delays)
            results[service] = error
            self.last[service] = {'ok': not error, 'at': int(time.time()), 'error': error}
        return results

    def attempt(self, send, photo, delays):
        for delay in (*delays, None):
            try:
                try:
                    send(photo)
                except AlertError as exc:
                    # A server without attachments still gets the words.
                    if not photo or exc.retry or exc.status in (401, 403, 404):
                        raise
                    photo = None
                    send(None)
                return ''
            except AlertError as exc:
                if not exc.retry or delay is None or self.stopping.wait(delay):
                    return str(exc)

    def run(self, job):
        """Do slow work (a photo, then an alert) on the sender thread. Dropped if far behind."""
        try:
            self.queue.put_nowait(job)
        except queue.Full:
            pass

    def start(self):
        if self.thread:
            return
        self.thread = threading.Thread(target=self.loop, name='forma-alerts', daemon=True)
        self.thread.start()

    def loop(self):
        while not self.stopping.is_set():
            try:
                job = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            self.run_one(job)

    def run_one(self, job):
        try:
            job()
        except Exception as exc:
            self.log('An alert or print photo failed: ' + type(exc).__name__)

    def drain(self):
        """Run everything waiting, on this thread. For tests."""
        while not self.queue.empty():
            self.queue.get_nowait()()

    def log(self, message):
        print(message, flush=True)


def register_alerts(app, db):
    alerts = Alerts(db)
    alerts.log = lambda message: app.logger.warning(message)
    app.extensions['alerts'] = alerts

    @app.get('/api/alerts')
    def alert_settings():
        return jsonify(alerts.public())

    @app.patch('/api/alerts')
    def save_alert_settings():
        alerts.update(request.get_json())
        return jsonify(alerts.public())

    @app.post('/api/alerts/test')
    def test_alerts():
        s = alerts.settings()
        if not (s['discord_url'] or s['ntfy_topic']):
            raise ValueError('Add Discord or a phone topic first, then save.')
        if not alerts.testing.acquire(blocking=False):
            return jsonify(error='A test is already being sent.'), 429
        try:
            alert = {
                'event': 'test',
                'title': 'Forma alerts are working',
                'message': 'You’ll hear from Forma here when a print needs you.',
            }
            return jsonify(results=alerts.deliver(alert, settings=s, delays=()))
        finally:
            alerts.testing.release()

    return alerts
