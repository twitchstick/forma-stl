"""Electricity used by recorded prints, read from smart plugs through Home Assistant.

A few minutes after a print ends, Forma asks Home Assistant for the plug's energy meter
over the time the print ran and keeps the difference. Asking afterwards, rather than
watching, means a restart of either side loses nothing and recent prints can be filled in.
Forma only sends GET requests, so it can never switch a plug. The access token works like
a password: it is never returned by the API, never logged, and never part of an error.
"""

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

from flask import jsonify, request

from alerts import OPENER, TOKEN, boolean, text_value
from print_history import OPEN_STATES, epoch, iso

POLL_SECONDS = 60
SETTLE = 600  # seconds after a print ends before its meter is read; some plugs report every five minutes
LOOK_BACK = 3600  # how far before the start a last reading is looked for
KEEP_TRYING = 86400  # a plug that was offline when the print ended may still catch up for this long
RETRY = 900  # seconds between those tries
PER_TICK = 25  # prints measured in one go
MAX_WATTS = 5000  # more than any household plug carries; a bigger jump is a glitch in the meter
SLACK = 1  # kWh a meter may jump by at once, because some only count in large steps
MAX_BYTES = 32 * 1024 * 1024
TIMEOUT = 20
KWH = {'Wh': 0.001, 'kWh': 1, 'MWh': 1000}
ENTITY = re.compile(r'^sensor\.[a-z0-9_]{1,200}$')
BROKEN = 'Something went wrong while reading your plugs.'
DEFAULTS = {'address': '', 'token': '', 'price': None}


class EnergyError(ValueError):
    """A problem with Home Assistant, worded for the owner. Never contains the token."""


def server_address(value):
    """http://192.168.1.10:8123 from whatever page of Home Assistant was copied."""
    message = 'Enter the address of Home Assistant, such as http://192.168.1.10:8123.'
    value = text_value(value)
    try:
        p = urlsplit(value)
        port = p.port
    except ValueError:
        raise ValueError(message) from None
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
        raise ValueError(message)
    if not re.fullmatch(r'[A-Za-z0-9._:-]+', p.hostname):
        raise ValueError(message)
    host = f'[{p.hostname}]' if ':' in p.hostname else p.hostname
    return f'{p.scheme}://{host}' + (f':{port}' if port else '')


def amount(value, message, high):
    """A positive number, or None for blank."""
    if value in ('', None):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= high:
        raise ValueError(message)
    return float(value)


def ask(address, token, path):
    """GET one Home Assistant API address and return its JSON."""
    req = urllib.request.Request(
        address + path, headers={'Authorization': 'Bearer ' + token, 'User-Agent': 'Forma/1.0'}, method='GET'
    )
    try:
        with OPENER.open(req, timeout=TIMEOUT) as response:
            body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise EnergyError('Home Assistant sent more than Forma can read.')
        return json.loads(body)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403):
            raise EnergyError('Home Assistant refused the access token. Create a new one and paste it here.') from None
        if status == 404:
            raise EnergyError('Home Assistant doesn’t have that sensor any more. Choose the plug again.') from None
        if 300 <= status < 400:
            raise EnergyError('That address redirects somewhere else. Enter Home Assistant’s own address.') from None
        raise EnergyError(f'Home Assistant had a problem (error {status}).') from None
    except EnergyError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # The text of these can hold the address, so only the kind of error is kept.
        reason = getattr(exc, 'reason', None)
        kind = type(reason).__name__ if isinstance(reason, Exception) else type(exc).__name__
        if kind == 'SSLCertVerificationError':
            raise EnergyError('Home Assistant’s HTTPS certificate isn’t trusted. Use its http:// address.') from None
        if kind == 'gaierror':
            raise EnergyError('Can’t find that address. Use Home Assistant’s IP address instead of a name.') from None
        if kind == 'JSONDecodeError':
            raise EnergyError('That address answered, but it isn’t Home Assistant.') from None
        raise EnergyError(f'Can’t reach Home Assistant ({kind}).') from None


def as_meter(state):
    """An energy meter from a Home Assistant state, or None when it is something else."""
    if not isinstance(state, dict) or not ENTITY.match(str(state.get('entity_id'))):
        return None
    facts = state.get('attributes') or {}
    if facts.get('device_class') != 'energy' or facts.get('unit_of_measurement') not in KWH:
        return None
    return {
        'id': state['entity_id'],
        'name': str(facts.get('friendly_name') or state['entity_id'])[:200],
        'unit': facts['unit_of_measurement'],
        'value': reading(state.get('state')),
    }


def reading(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None  # 'unavailable' or 'unknown'
    return value if 0 <= value < 1e12 else None


def readings(answer, unit):
    """[(when, kWh or None)] from the history API, oldest first."""
    rows = answer[0] if isinstance(answer, list) and answer and isinstance(answer[0], list) else []
    result = []
    for row in rows:
        unit = (row.get('attributes') or {}).get('unit_of_measurement') or unit
        value = reading(row.get('state'))
        when = row.get('last_changed') or row.get('last_updated')
        if when:
            result.append((epoch(when), None if value is None else value * KWH.get(unit, 1)))
    return sorted(result, key=lambda r: r[0])


def running_total(rows):
    """[(when, kWh counted since the first reading)] without the resets and glitches of real meters.

    A meter that falls has started again from zero, such as one that counts today's use.
    """
    result, total, last, peak = [], 0.0, None, 0.0
    for when, value in rows:
        if value is None:
            continue
        if last is not None:
            most = MAX_WATTS / 1000 * (when - result[-1][0]) / 3600 + SLACK
            step = value - last
            if step < 0 and value >= last * 0.9:
                continue  # noise, which Home Assistant ignores too
            if step < 0:
                step = value if value <= most else 0
            elif step > most:
                # Back from a false zero: only what is above the old reading is new.
                step = value - peak if 0 <= value - peak <= most else 0
            total += step
        last, peak = value, max(peak, value)
        result.append((when, total))
    return result


def used_between(rows, start, end):
    """(kWh, estimated) a meter counted between two moments, or None when it can't be told."""
    counted = running_total(rows)
    before = [r for r in counted if r[0] <= start]
    if not before:
        return None
    base = before[-1][1]
    at, total = [r for r in counted if r[0] <= end][-1]
    after = next((r for r in counted if r[0] > end), None)
    silent = [value for when, value in rows if when <= end][-1] is None
    if after:
        # The first reading after the end belongs partly to the print.
        since = max(at, start)
        total += (after[1] - total) * (end - since) / (after[0] - since)
    elif silent:
        return None
    used = total - base
    # A printer that ran always uses something, so zero means the plug did not count.
    return (used, silent) if used > 0 else None


class Energy:
    """Settings, which plug feeds which printer, and one background reader."""

    def __init__(self, db, clock=time.time):
        self.db, self.clock = db, clock
        self.stopping = threading.Event()
        self.thread = None
        self.later = {}  # job id -> when to try it again
        self.problem = ''  # why the last reading failed, for the owner
        self.log = lambda message: print(message, flush=True)
        with db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS energy_settings(id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS printer_energy(printer_id TEXT PRIMARY KEY REFERENCES printers(id) ON DELETE CASCADE,entity TEXT NOT NULL DEFAULT '',entity_name TEXT NOT NULL DEFAULT '',unit TEXT NOT NULL DEFAULT 'kWh',watts REAL,since TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS print_energy(job_id TEXT PRIMARY KEY REFERENCES print_jobs(id) ON DELETE CASCADE,kwh REAL,cost REAL,source TEXT NOT NULL,approx INTEGER NOT NULL DEFAULT 0);
            ''')

    # --- Settings ---

    def settings(self, c):
        row = c.execute('SELECT value FROM energy_settings WHERE id=1').fetchone()
        saved = json.loads(row[0]) if row else {}
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    def save(self, c, s):
        c.execute(
            'INSERT INTO energy_settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
            (json.dumps(s),),
        )

    def public(self):
        with self.db() as c:
            s = self.settings(c)
            printers = c.execute(
                "SELECT p.id,p.name,COALESCE(e.entity,'') AS entity,COALESCE(e.entity_name,'') AS entity_name,e.watts "
                'FROM printers p LEFT JOIN printer_energy e ON e.printer_id=p.id ORDER BY p.name COLLATE NOCASE'
            ).fetchall()
        return {
            'address': s['address'],
            'connected': bool(s['token']),
            'price': s['price'],
            'printers': [dict(p) for p in printers],
            'problem': self.problem,
        }

    def connect(self, p):
        """Save an address and token once they have worked, and list the meters found."""
        with self.db() as c:
            s = self.settings(c)
        address = server_address(p.get('address'))
        token = text_value(p.get('token') or '')
        if token and not TOKEN.match(token):
            raise ValueError('That access token has characters a token cannot have.')
        if not token:
            # A token belongs to one server; never send it to another.
            token = s['token'] if address == s['address'] else ''
        if not token:
            raise ValueError('Paste an access token from Home Assistant.')
        meters = self.meters(address, token)
        with self.db() as c:
            self.save(c, {**self.settings(c), 'address': address, 'token': token})
        self.problem = ''
        self.later.clear()
        return meters

    def meters(self, address=None, token=None):
        if not token:
            with self.db() as c:
                s = self.settings(c)
            address, token = s['address'], s['token']
        if not token:
            raise ValueError('Connect Home Assistant first.')
        states = ask(address, token, '/api/states')
        if not isinstance(states, list):
            raise EnergyError('That address answered, but it isn’t Home Assistant.')
        found = [m for m in map(as_meter, states) if m]
        return sorted(found, key=lambda m: m['name'].casefold())

    def disconnect(self):
        with self.db() as c:
            self.save(c, {**self.settings(c), 'address': '', 'token': ''})
            c.execute("UPDATE printer_energy SET entity='',entity_name=''")
        self.problem = ''

    def update(self, p):
        """Price, and the plug or usual watts of each printer."""
        if not isinstance(p, dict) or not isinstance(p.get('printers', {}), dict):
            raise ValueError('Send the electricity settings as an object.')
        chosen = {}
        for id, link in p.get('printers', {}).items():
            if not isinstance(link, dict):
                raise ValueError('Choose a plug for the printer.')
            entity = text_value(link.get('entity') or '')
            if entity and not ENTITY.match(entity):
                raise ValueError('Choose a plug from the list.')
            watts = amount(link.get('watts'), 'Enter the usual watts as a number from 1 to 5000.', MAX_WATTS)
            chosen[id] = (entity, watts)
        price = amount(p.get('price'), 'Enter the price of one kWh as a number, such as 0.17.', 1000)
        recent, reprice = boolean(p.get('recent', False)), boolean(p.get('reprice', False))
        with self.db() as c:
            links = {r['printer_id']: dict(r) for r in c.execute('SELECT * FROM printer_energy')}
            printers = {r[0] for r in c.execute('SELECT id FROM printers')}
        if set(chosen) - printers:
            raise ValueError('That printer is no longer in Forma. Reload the page.')
        plugs = [e for e, _ in ({k: (v['entity'], 0) for k, v in links.items()} | chosen).values() if e]
        if len(plugs) != len(set(plugs)):
            raise ValueError('Two printers can’t share a plug, or its electricity would count twice.')
        fresh = {e for id, (e, _) in chosen.items() if e and e != links.get(id, {}).get('entity')}
        # Looked up outside the database, so a slow Home Assistant never blocks Forma.
        meters = {m['id']: m for m in self.meters()} if fresh else {}
        if fresh - set(meters):
            raise ValueError('Home Assistant doesn’t have that sensor any more. Choose the plug again.')
        with self.db() as c:
            for id, (entity, watts) in chosen.items():
                old = links.get(id) or {'entity': '', 'entity_name': '', 'unit': 'kWh', 'watts': None, 'since': ''}
                if (entity, watts) == (old['entity'], old['watts']):
                    continue
                new = {**old, 'entity': entity, 'watts': watts}
                if entity in fresh:
                    # Without 'recent', this plug says nothing about prints from before today's choice.
                    new |= {'entity_name': meters[entity]['name'], 'unit': meters[entity]['unit']}
                    new['since'] = '' if recent else iso(self.clock())
                c.execute(
                    'INSERT OR REPLACE INTO printer_energy(printer_id,entity,entity_name,unit,watts,since) VALUES (?,?,?,?,?,?)',
                    (id, entity, new['entity_name'] if entity else '', new['unit'], watts, new['since']),
                )
                # Work out again what was only estimated or could not be found.
                c.execute(
                    "DELETE FROM print_energy WHERE source!='meter' "
                    'AND job_id IN (SELECT id FROM print_jobs WHERE printer_id=?)',
                    (id,),
                )
            s = self.settings(c)
            if 'price' in p:
                self.save(c, {**s, 'price': price})
                if price is not None:
                    # Prints keep the price they were printed at, unless the owner says otherwise.
                    c.execute(
                        'UPDATE print_energy SET cost=kwh*? WHERE kwh IS NOT NULL AND (cost IS NULL OR ?)',
                        (price, reprice),
                    )
        self.later.clear()

    # --- Reading ---

    def start(self):
        if not self.thread:
            self.thread = threading.Thread(target=self.loop, name='forma-energy', daemon=True)
            self.thread.start()

    def loop(self):
        failed = 0
        while not self.stopping.wait(POLL_SECONDS * min(2**failed, 15)):
            try:
                self.tick()
                failed = 0
                self.problem = '' if self.problem == BROKEN else self.problem
            except Exception as exc:
                if not isinstance(exc, EnergyError):
                    self.problem = BROKEN
                if not failed:  # Once per streak.
                    self.log('Electricity could not be read: ' + (self.problem or type(exc).__name__))
                failed += 1

    def tick(self):
        now = self.clock()
        with self.db() as c:
            s = self.settings(c)
            jobs = c.execute(
                'SELECT j.id,j.printer_id,j.started_at,j.ended_at,j.approx,e.entity,e.entity_name,e.unit,e.watts,e.since '
                'FROM print_jobs j JOIN printer_energy e ON e.printer_id=j.printer_id '
                'LEFT JOIN print_energy x ON x.job_id=j.id '
                f'WHERE x.job_id IS NULL AND j.state NOT IN ({",".join("?" * len(OPEN_STATES))}) AND j.ended_at<=? '
                "AND (e.entity!='' OR e.watts IS NOT NULL) ORDER BY j.started_at DESC,j.id",
                (*OPEN_STATES, iso(now - SETTLE)),
            ).fetchall()
        self.later = {id: at for id, at in self.later.items() if at > now}
        gone = set()  # printers whose older readings Home Assistant has already thrown away
        for job in [j for j in jobs if j['id'] not in self.later][:PER_TICK]:
            found = None
            metered = job['entity'] and s['token'] and job['started_at'] >= job['since']
            if metered and job['printer_id'] not in gone:
                try:
                    rows = self.history(s, job)
                except EnergyError as exc:
                    self.problem = str(exc)
                    raise
                self.problem = ''
                if not rows:
                    gone.add(job['printer_id'])
                    if now - epoch(job['ended_at']) < KEEP_TRYING:
                        self.problem = f'Home Assistant keeps no history for “{job["entity_name"]}”.'
                else:
                    found = used_between(rows, epoch(job['started_at']), epoch(job['ended_at']))
                    if found is None and now - epoch(job['ended_at']) < KEEP_TRYING:
                        self.later[job['id']] = now + RETRY
                        continue
            self.keep(job, found, s['price'])

    def history(self, s, job):
        start, end = epoch(job['started_at']), epoch(job['ended_at'])
        # An offline plug is given a day to report again; its next reading holds what was missed.
        until = min(self.clock(), end + KEEP_TRYING)
        path = (
            f'/api/history/period/{quote(iso(start - LOOK_BACK), safe="")}?filter_entity_id={job["entity"]}'
            f'&end_time={quote(iso(until), safe="")}&minimal_response'
        )
        return readings(ask(s['address'], s['token'], path), job['unit'])

    def keep(self, job, found, price):
        source, approx, kwh = 'none', False, None
        if found:
            source, kwh, approx = 'meter', round(found[0], 4), found[1] or bool(job['approx'])
        elif job['watts']:
            hours = (epoch(job['ended_at']) - epoch(job['started_at'])) / 3600
            source, kwh, approx = 'estimate', round(job['watts'] / 1000 * hours, 4), True
        cost = None if kwh is None or price is None else kwh * price
        with self.db() as c:
            # The print may have been removed while Home Assistant was answering.
            c.execute(
                'INSERT OR IGNORE INTO print_energy(job_id,kwh,cost,source,approx) '
                'SELECT id,?,?,?,? FROM print_jobs WHERE id=?',
                (kwh, cost, source, approx, job['id']),
            )

    def total_used(self, c, where, args):
        row = c.execute(
            f'SELECT sum(x.kwh),sum(x.cost) FROM print_energy x JOIN print_jobs j ON x.job_id=j.id WHERE {where}', args
        ).fetchone()
        return {'kwh': None if row[0] is None else round(row[0], 3), 'energy_cost': row[1]}

    def usage_of(self, c, job_ids):
        """{job id: {'kwh', 'cost', 'approx'}} of prints whose electricity is known."""
        rows = c.execute(
            f'SELECT job_id,kwh,cost,approx FROM print_energy WHERE kwh IS NOT NULL AND job_id IN ({",".join("?" * len(job_ids))})',
            tuple(job_ids),
        )
        return {r['job_id']: {'kwh': r['kwh'], 'cost': r['cost'], 'approx': bool(r['approx'])} for r in rows}


def register_energy(app, db):
    energy = Energy(db)
    energy.log = lambda message: app.logger.warning(message)
    app.extensions['energy'] = energy

    def public(**more):
        with db() as c:
            currency = app.extensions['filament'].settings(c)['currency']
        return jsonify(**energy.public(), currency=currency, **more)

    @app.get('/api/energy')
    def energy_settings():
        return public()

    @app.patch('/api/energy')
    def save_energy_settings():
        energy.update(request.get_json())
        return public()

    @app.get('/api/energy/meters')
    def energy_meters():
        return jsonify(meters=energy.meters())

    @app.post('/api/energy/connection')
    def connect_energy():
        p = request.get_json()
        if not isinstance(p, dict):
            raise ValueError('Send the details as an object.')
        meters = energy.connect(p)
        return public(meters=meters)

    @app.delete('/api/energy/connection')
    def disconnect_energy():
        energy.disconnect()
        return public()

    return energy
