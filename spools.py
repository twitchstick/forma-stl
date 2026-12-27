"""Filament spools: what is on the shelf, what is loaded where, and what each print used.

The grams come from the sliced file, or from the printer when it measures its spools.
When neither is known, or it is unclear which spool a print used, nothing is subtracted
and the print is listed for the owner to fill in. Nothing here sends anything to a printer.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from flask import abort, jsonify, request, send_from_directory

from catalog_tools import text
from spool_import import read_export

SLOT = re.compile(r'^(external|\d{1,3}):\d{1,3}$')
COLOR = re.compile(r'^#[0-9A-Fa-f]{6}$')
CURRENCIES = ('USD', 'EUR', 'GBP', 'CAD', 'AUD', 'NZD', 'CHF', 'SEK', 'NOK', 'DKK', 'PLN', 'JPY')
DEFAULTS = {'low_grams': 150, 'currency': 'USD'}
MAX_GRAMS = 20_000
MAX_COPIES = 50
MAX_ROWS = 32
STEADY = 3  # looks in a row before a changed slot is believed: a printer re-reads a spool in steps
SAME_COLOR = 90  # how far apart (0 to 441) two colours may be and still be one filament
ATTENTION_DAYS = 30
LEFT = '(s.start_grams-COALESCE((SELECT sum(u.grams) FROM filament_usage u WHERE u.spool_id=s.id),0))'


# ---------- Working out what a print used ----------


def slot_key(unit, tray):
    return f'{unit}:{tray}'


def loaded_slots(status, tags=None):
    """{slot: what the printer says is in it}, from one printer's status."""
    ams, tags, slots = (status or {}).get('ams') or {}, tags or {}, {}
    groups = [(u['name'], u.get('slot') or 'Slot', u['trays']) for u in ams.get('units') or []]
    if ams.get('external'):
        groups.append(('External spool', '', [ams['external']]))
    for name, word, trays in groups:
        for t in trays:
            if t['id'] is None or t['unit'] is None:
                continue
            tag, grams = tags.get((t['unit'], t['id'])) or ('', None)
            key = slot_key(t['unit'], t['id'])
            slots[key] = {
                'slot': key,
                # A U1's toolheads need no unit in front of them.
                'label': name if not word else (f'{name} · ' if word == 'Slot' else '') + f'{word} {t["id"] + 1}',
                'material': t['material'] or '',
                'name': t['name'] or '',
                'color': t['color'] or '',
                'remaining': t['remaining'] or None,  # Bambu printers also say 0 when they do not know.
                'empty': t['empty'],
                'tag': tag,
                'net_grams': grams,
            }
    return slots


def distance(a, b):
    """How different two #RRGGBB colours are, from 0 to 441. An unknown colour is neither near nor far."""
    if not (COLOR.match(a or '') and COLOR.match(b or '')):
        return SAME_COLOR
    parts = ((int(a[n : n + 2], 16) - int(b[n : n + 2], 16)) ** 2 for n in (1, 3, 5))
    return sum(parts) ** 0.5


def pair_up(needs, fed):
    """Which slot fed each filament of a sliced file: a list of slots, None where it is not clear."""

    def fits(need, slot):
        a, b = need['material'].strip().lower(), slot['material'].strip().lower()
        return not a or not b or a == b

    result, free = [None] * len(needs), dict(fed)
    pairs = sorted(
        (distance(need['color'], slot['color']), n, key)
        for n, need in enumerate(needs)
        for key, slot in fed.items()
        if fits(need, slot)
    )
    for far, n, key in pairs:
        if far < SAME_COLOR and result[n] is None and key in free:
            result[n] = key
            del free[key]
    # Colours in the slicer are often left as they were. What is left over fits only if there is one way to do it.
    rest = [n for n, key in enumerate(result) if key is None]
    if len(rest) == len(free) == 1:
        [(key, slot)] = free.items()
        if fits(needs[rest[0]], slot):
            result[rest[0]] = key
            del free[key]
    # Another slot with the same filament also fed the print, as when one spool takes over from an empty one:
    # how much came from which is not known.
    for n, key in enumerate(result):
        if key and any(fits(fed[key], s) and distance(fed[key]['color'], s['color']) < 10 for s in free.values()):
            result[n] = None
    return result


def share_printed(job):
    """The part of the file that was printed, or None when that is not known."""
    if job['state'] == 'success':
        return 1
    if job['state'] in ('failed', 'cancelled') and job['percent'] is not None:
        return job['percent'] / 100
    return None


def used_by(job, feeds, needs, sizes):
    """What one ended print used: [{slot, name, color, grams, approx, source}]. [] when it is not known.

    feeds is what the recorder saw; needs is the sliced file's own list for the plate;
    sizes is {slot: grams on a full spool}.
    """
    share, fed, rows = share_printed(job), feeds.get('slots') or {}, []
    if share is None:
        return []

    def row(slot, grams, source, approx, need=None):
        seen = fed.get(slot) or {}
        rows.append(
            {
                'slot': slot or '',
                'name': seen.get('name') or seen.get('material') or (need or {}).get('material') or '',
                'color': seen.get('color') or (need or {}).get('color') or '',
                'grams': round(grams, 2),
                'approx': int(bool(approx or share < 1)),
                'source': source,
            }
        )

    plan = {slot: grams for slot, grams in (feeds.get('plan') or {}).items() if grams > 0}
    if plan:
        for slot, grams in plan.items():
            row(slot, grams * share, 'printer', False)
    elif needs:
        for need, slot in zip(needs, pair_up(needs, fed)):
            row(slot, need['grams'] * share, 'file', False, need)
    else:
        # A printer that measures its spools does so in whole percents, so this is a rough figure.
        for slot, seen in fed.items():
            first, last, size = seen.get('first'), seen.get('last'), sizes.get(slot)
            if first is None or last is None or first - last < 1 or not size:
                return []  # Part of the answer would look like all of it.
            row(slot, (first - last) / 100 * size, 'measured', True)
    return [r for r in rows if r['grams'] > 0]


def spool_label(spool):
    """Such as "Bambu Lab PLA Matte Charcoal", without saying the material twice."""
    name, material = spool['name'], spool['material']
    said = re.search(rf'(?<!\w){re.escape(material)}(?!\w)', name, re.IGNORECASE)  # but "Platinum" is no PLA
    both = name if said else f'{material} {name}'
    return ' '.join(f'{spool["brand"]} {both}'.split())


# ---------- Checking what the owner typed ----------


def number(value, message, low=0, high=MAX_GRAMS):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(message)
    return round(float(value), 2)


def spool_fields(p, new=False):
    """The columns to store, from what the page sent."""
    fields = {}
    for key, limit in (('brand', 60), ('name', 80), ('notes', 1000)):
        if key in p:
            fields[key] = text(p[key], limit)
    if new or 'material' in p:
        fields['material'] = text(p.get('material', ''), 40)
        if not fields['material']:
            raise ValueError('Enter the material, such as PLA.')
    if 'color' in p:
        if p['color'] and not (isinstance(p['color'], str) and COLOR.match(p['color'])):
            raise ValueError('Choose a color.')
        fields['color'] = (p['color'] or '').upper()
    if new or 'net_grams' in p:
        fields['net_grams'] = number(
            p.get('net_grams', 1000), 'Enter how much filament a full spool holds, in grams.', 1
        )
    if 'price' in p:
        price = p['price']
        fields['price'] = None if price is None else number(price, 'Enter the price as a number.', 0, 1_000_000)
    if 'low_grams' in p:
        low = p['low_grams']
        fields['low_grams'] = None if low is None else number(low, 'Enter the low-spool warning in grams.')
    return fields


class Filament:
    def __init__(self, db, monitor, file_needs):
        self.db, self.monitor = db, monitor
        self.file_needs = file_needs  # callable(c, job) -> the sliced file's filaments for what was printed
        self.changed = {}  # (printer id, slot or spool) -> how many looks in a row something else was there
        with db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS spools(id TEXT PRIMARY KEY,material TEXT NOT NULL,brand TEXT NOT NULL DEFAULT '',name TEXT NOT NULL DEFAULT '',color TEXT NOT NULL DEFAULT '',net_grams REAL NOT NULL,start_grams REAL NOT NULL,price REAL,low_grams REAL,notes TEXT NOT NULL DEFAULT '',printer_id TEXT REFERENCES printers(id) ON DELETE SET NULL,slot TEXT NOT NULL DEFAULT '',slot_mark TEXT NOT NULL DEFAULT '',tag TEXT NOT NULL DEFAULT '',ref TEXT NOT NULL DEFAULT '',finished_at TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS filament_usage(id TEXT PRIMARY KEY,job_id TEXT REFERENCES print_jobs(id) ON DELETE SET NULL,spool_id TEXT REFERENCES spools(id) ON DELETE SET NULL,grams REAL NOT NULL,cost REAL,approx INTEGER NOT NULL DEFAULT 0,source TEXT NOT NULL,slot TEXT NOT NULL DEFAULT '',name TEXT NOT NULL DEFAULT '',color TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS filament_usage_spool ON filament_usage(spool_id);
            CREATE INDEX IF NOT EXISTS filament_usage_job ON filament_usage(job_id);
            CREATE TABLE IF NOT EXISTS filament_settings(id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL);
            ''')

    # --- Reading ---

    def settings(self, c):
        row = c.execute('SELECT value FROM filament_settings WHERE id=1').fetchone()
        saved = json.loads(row[0]) if row else {}
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    def spools(self, c, where='1=1', args=()):
        default = self.settings(c)['low_grams']
        result = []
        for row in c.execute(
            f'SELECT s.*,{LEFT} AS left_grams FROM spools s WHERE {where} ORDER BY s.created_at', args
        ):
            s = dict(row)
            s['left_grams'] = max(0, round(s['left_grams'], 1))
            s['label'] = spool_label(s)
            s['low'] = not s['finished_at'] and s['left_grams'] < (
                default if s['low_grams'] is None else s['low_grams']
            )
            result.append(s)
        return result

    def in_slots(self, c, printer_id):
        """{slot: spool} for one printer."""
        return {s['slot']: s for s in self.spools(c, "s.printer_id=? AND s.slot!=''", (printer_id,))}

    def decorate(self, printers):
        """Add the spool Forma keeps for each slot to live printer statuses."""
        with self.db() as c:
            for p in printers:
                ams = (p.get('status') or {}).get('ams')
                if not ams:
                    continue
                spools = self.in_slots(c, p['id'])
                trays = [t for u in ams['units'] for t in u['trays']] + ([ams['external']] if ams['external'] else [])
                for t in trays:
                    s = spools.get(slot_key(t['unit'], t['id']))
                    if s and not t['empty']:
                        t['spool'] = {k: s[k] for k in ('id', 'label', 'left_grams', 'low')}
        return printers

    def printer_slots(self, row):
        """{slot: what is in it} for a connected printer, or None when it is not known."""
        status = self.monitor.status(row).get('status')
        if not status:
            return None
        with self.monitor.lock:
            conn = self.monitor.connections.get(row['id'])
        return loaded_slots(status, (conn.job_facts() or {}).get('tags') if conn else None)

    # --- Following spools from slot to slot ---

    def place(self, c, spool_id, printer_id, slot, stamp):
        """Put a spool in a slot, taking out the one that was there. An empty slot takes the spool off the printer."""
        if printer_id and slot:
            c.execute(
                "UPDATE spools SET printer_id=NULL,slot='',slot_mark='',updated_at=? WHERE printer_id=? AND slot=? AND id!=?",
                (stamp, printer_id, slot, spool_id),
            )
        else:
            printer_id, slot = None, ''
        c.execute(
            "UPDATE spools SET printer_id=?,slot=?,slot_mark='',updated_at=? WHERE id=?",
            (printer_id, slot, stamp, spool_id),
        )

    def steady(self, key, different):
        """True once something else has been seen often enough in a row to believe it."""
        if not different:
            self.changed.pop(key, None)
            return False
        self.changed[key] = self.changed.get(key, 0) + 1
        if self.changed[key] < STEADY:
            return False
        del self.changed[key]
        return True

    def watch(self, c, printer_id, slots, stamp):
        """Notice swapped spools. An empty slot says nothing: the same spool often goes back in."""
        rows = c.execute(
            "SELECT id,slot,slot_mark,tag FROM spools WHERE printer_id=? AND slot!=''", (printer_id,)
        ).fetchall()
        for s in rows:
            slot = slots.get(s['slot'])
            if not slot or slot['empty']:
                continue
            mark = slot['tag'] or f'{slot["material"]}|{slot["color"]}'
            if not s['slot_mark']:
                # The owner just said this spool is here, so what the printer reports is this spool.
                known = slot['tag'] and c.execute('SELECT 1 FROM spools WHERE tag=?', (slot['tag'],)).fetchone()
                tag = slot['tag'] if slot['tag'] and not known and not s['tag'] else s['tag']
                c.execute('UPDATE spools SET slot_mark=?,tag=? WHERE id=?', (mark, tag, s['id']))
            elif self.steady((printer_id, s['id']), mark != s['slot_mark']):
                self.place(c, s['id'], None, '', stamp)
        for key, slot in slots.items():
            if not slot['tag'] or slot['empty']:
                continue
            s = c.execute('SELECT id,printer_id,slot FROM spools WHERE tag=? AND finished_at IS NULL', (slot['tag'],))
            s = s.fetchone()
            if s and self.steady((printer_id, key), (s['printer_id'], s['slot']) != (printer_id, key)):
                self.place(c, s['id'], printer_id, key, stamp)

    # --- Recording what a print used ---

    def feed(self, feeds, obs):
        """Add what one look at a running print shows to what is known about its filament."""
        slots = feeds.setdefault('slots', {})
        for key in obs['fed']:
            seen = obs['slots'].get(key)
            if not seen or seen['empty']:
                continue
            old = slots.setdefault(
                key,
                {
                    'material': seen['material'],
                    'name': seen['name'],
                    'color': seen['color'],
                    'first': seen['remaining'],
                    'last': seen['remaining'],
                },
            )
            if seen['remaining'] is not None:
                old['last'] = seen['remaining']
                old['first'] = seen['remaining'] if old['first'] is None else old['first']
        if obs['plan'] and not feeds.get('plan'):
            feeds['plan'] = obs['plan']
        return feeds

    def settle(self, c, job, stamp):
        """Subtract what an ended print used. Returns the spools that just became low."""
        feeds, spools = json.loads(job['feeds'] or '{}'), {}
        if job['printer_id']:
            spools = self.in_slots(c, job['printer_id'])
        rows = used_by(job, feeds, self.file_needs(c, job), {slot: s['net_grams'] for slot, s in spools.items()})
        for r in rows:
            spool = spools.get(r['slot'])
            self.add_usage(c, job['id'], spool, r, job['ended_at'])
        tracking = c.execute('SELECT 1 FROM spools WHERE finished_at IS NULL').fetchone()
        nothing = share_printed(job) == 0  # cancelled before it began
        done = not tracking or nothing or bool(rows) and all(r['slot'] in spools for r in rows)
        c.execute('UPDATE print_jobs SET weighed=? WHERE id=?', (int(done), job['id']))
        return self.became_low(c, spools.values())

    def became_low(self, c, before):
        old = {s['id']: s for s in before if not s['low']}
        return [s for s in self.spools(c) if s['low'] and s['id'] in old] if old else []

    def add_usage(self, c, job_id, spool, r, stamp):
        cost = r['grams'] * spool['price'] / spool['net_grams'] if spool and spool['price'] is not None else None
        c.execute(
            'INSERT INTO filament_usage(id,job_id,spool_id,grams,cost,approx,source,slot,name,color,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (
                str(uuid.uuid4()),
                job_id,
                spool['id'] if spool else None,
                r['grams'],
                cost,
                r['approx'],
                r['source'],
                r['slot'],
                spool['label'] if spool else r['name'],
                spool['color'] if spool else r['color'],
                stamp,
            ),
        )

    def usage_of(self, c, job_ids):
        """{job id: [what it used]}"""
        result = {id: [] for id in job_ids}
        marks = ','.join('?' * len(result))
        for r in c.execute(
            f'SELECT id,job_id,spool_id,grams,cost,approx,name,color FROM filament_usage WHERE job_id IN ({marks}) '
            'ORDER BY grams DESC,id',
            tuple(result),
        ):
            row = dict(r)
            row['approx'] = bool(row['approx'])
            result[row.pop('job_id')].append(row)
        return result

    def total_used(self, c, where='1=1', args=()):
        """Grams and cost of prints. Corrections by hand are not something a print used."""
        row = c.execute(
            "SELECT COALESCE(sum(u.grams),0),sum(u.cost) FROM filament_usage u WHERE u.source!='adjust' AND " + where,
            args,
        ).fetchone()
        return {'grams': round(row[0], 1), 'cost': None if row[1] is None else round(row[1], 2)}


def register_filament(app, db):
    filament = Filament(db, app.extensions['printer_monitor'], app.extensions['plate_filaments'])
    app.extensions['filament'] = filament

    def now():
        return datetime.now(timezone.utc).isoformat()

    def payload():
        p = request.get_json()
        if not isinstance(p, dict):
            raise ValueError('Send the details as an object.')
        return p

    def spool_or_404(c, id):
        found = filament.spools(c, 's.id=?', (id,))
        if not found:
            abort(404, 'Spool not found.')
        return found[0]

    def public(s):
        return {k: v for k, v in s.items() if k not in ('tag', 'slot_mark', 'ref', 'start_grams', 'updated_at')}

    def insert(c, id, fields):
        row = {'id': id, **fields, 'created_at': now(), 'updated_at': now()}
        c.execute(
            'INSERT INTO spools(' + ','.join(row) + ') VALUES (' + ','.join('?' * len(row)) + ')', tuple(row.values())
        )

    def wanted_slot(c, p):
        """(printer id, slot) the owner chose, or (None, '') for the shelf."""
        printer_id, slot = p.get('printer_id') or None, p.get('slot') or ''
        if not printer_id and not slot:
            return None, ''
        if not (isinstance(slot, str) and SLOT.match(slot) and isinstance(printer_id, str)):
            raise ValueError('Choose where the spool is loaded.')
        if not c.execute('SELECT 1 FROM printers WHERE id=?', (printer_id,)).fetchone():
            raise ValueError('Choose one of your printers.')
        return printer_id, slot

    @app.get('/filament')
    def filament_page():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/filament')
    def filament_overview():
        since = (datetime.now(timezone.utc) - timedelta(days=ATTENTION_DAYS)).isoformat()
        printers = []
        for row in filament.monitor.rows():
            slots = filament.printer_slots(row) if row['conn_kind'] and row['conn_enabled'] else None
            if slots:
                listed = [{k: v for k, v in s.items() if k != 'tag'} for s in slots.values()]
                printers.append({'id': row['id'], 'name': row['name'], 'slots': listed})
        with db() as c:
            spools = [public(s) for s in filament.spools(c)]
            jobs = [
                dict(r)
                for r in c.execute(
                    'SELECT id,name,printer_name,state,percent,ended_at,filaments FROM print_jobs '
                    "WHERE weighed=0 AND state NOT IN ('printing','paused') AND ended_at>=? "
                    'ORDER BY ended_at DESC LIMIT 50',
                    (since,),
                )
            ]
            usage = filament.usage_of(c, [j['id'] for j in jobs]) if jobs else {}
            for job in jobs:
                job['filaments'], job['usage'] = json.loads(job['filaments']), usage[job['id']]
            result = {
                'spools': spools,
                'printers': printers,
                'attention': jobs,
                'settings': {**filament.settings(c), 'currencies': CURRENCIES},
                'recent': {'days': ATTENTION_DAYS, **filament.total_used(c, 'u.created_at>=?', (since,))},
            }
        return jsonify(result)

    @app.patch('/api/filament/settings')
    def filament_settings():
        p = payload()
        with db() as c:
            s = filament.settings(c)
            if 'low_grams' in p:
                s['low_grams'] = number(p['low_grams'], 'Enter the low-spool warning in grams.')
            if 'currency' in p:
                if p['currency'] not in CURRENCIES:
                    raise ValueError('Choose a currency from the list.')
                s['currency'] = p['currency']
            c.execute(
                'INSERT INTO filament_settings VALUES (1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                (json.dumps(s),),
            )
        return jsonify(ok=True)

    @app.post('/api/spools')
    def add_spools():
        p = payload()
        fields = {'brand': '', 'name': '', 'notes': '', 'color': '', 'price': None, 'low_grams': None}
        fields.update(spool_fields(p, new=True))
        left = p.get('left_grams')
        fields['start_grams'] = (
            fields['net_grams'] if left is None else number(left, 'Enter how much is left on the spool, in grams.')
        )
        copies = p.get('copies', 1)
        if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= MAX_COPIES:
            raise ValueError(f'Add from 1 to {MAX_COPIES} spools at a time.')
        ids = [str(uuid.uuid4()) for _ in range(copies)]
        with db() as c:
            printer_id, slot = wanted_slot(c, p)
            for id in ids:
                insert(c, id, fields)
            if slot:
                filament.place(c, ids[0], printer_id, slot, now())
        return jsonify(ids=ids), 201

    @app.post('/api/spools/import')
    def import_spools():
        """Look through an exported spool list, and with 'save' add the spools that are not here yet."""
        p = payload()
        for key in ('save', 'used_up'):
            if not isinstance(p.get(key, False), bool):
                raise ValueError('Use true or false.')
        items, problems, already, added = [], [], 0, 0
        with db() as c:
            known = {r[0] for r in c.execute("SELECT ref FROM spools WHERE ref!=''")}
            for line, spool, problem in read_export(p.get('csv')):
                try:
                    if problem:
                        raise ValueError(problem)
                    fields = spool_fields(spool, new=True)
                    left = number(spool['left_grams'], 'The weight that is left is not possible.')
                except ValueError as error:
                    problems.append({'line': line, 'message': str(error)})
                    continue
                if spool['ref'] in known:
                    already += 1
                    continue
                known.add(spool['ref'])
                used_up = spool['used_up']
                shown = {k: fields[k] for k in ('material', 'color', 'net_grams')}
                items.append({**shown, 'label': spool_label(fields), 'left_grams': left, 'used_up': used_up})
                if p.get('save') and (p.get('used_up') or not used_up):
                    fields.update(start_grams=left, ref=spool['ref'], finished_at=now() if used_up else None)
                    insert(c, str(uuid.uuid4()), fields)
                    added += 1
        return jsonify(items=items, already=already, problems=problems, added=added)

    @app.patch('/api/spools/<id>')
    def edit_spool(id):
        p = payload()
        fields = spool_fields(p)
        with db() as c:
            old = spool_or_404(c, id)
            if 'finished' in p:
                if not isinstance(p['finished'], bool):
                    raise ValueError('Use true or false.')
                fields['finished_at'] = (old['finished_at'] or now()) if p['finished'] else None
            fields['updated_at'] = now()
            c.execute('UPDATE spools SET ' + ','.join(k + '=?' for k in fields) + ' WHERE id=?', (*fields.values(), id))
            if p.get('left_grams') is not None:
                left = number(p['left_grams'], 'Enter how much is left on the spool, in grams.')
                exact = c.execute(f'SELECT {LEFT} FROM spools s WHERE s.id=?', (id,)).fetchone()[0]
                if abs(left - max(0, exact)) >= 0.05:
                    c.execute(
                        "INSERT INTO filament_usage(id,spool_id,grams,source,created_at) VALUES (?,?,?,'adjust',?)",
                        (str(uuid.uuid4()), id, exact - left, now()),
                    )
            if fields.get('finished_at'):
                filament.place(c, id, None, '', now())
            elif 'slot' in p:
                place = wanted_slot(c, p)
                if place != (old['printer_id'], old['slot']):
                    filament.place(c, id, *place, now())
            if 'price' in fields or 'net_grams' in fields:
                s = spool_or_404(c, id)
                c.execute(
                    "UPDATE filament_usage SET cost=grams*?/? WHERE spool_id=? AND source!='adjust'",
                    (s['price'], s['net_grams'], id),
                )
        return jsonify(ok=True)

    @app.delete('/api/spools/<id>')
    def remove_spool(id):
        with db() as c:
            spool_or_404(c, id)
            c.execute("DELETE FROM filament_usage WHERE spool_id=? AND source='adjust'", (id,))
            c.execute('DELETE FROM spools WHERE id=?', (id,))
        return jsonify(ok=True)

    @app.get('/api/spools/<id>/usage')
    def spool_usage(id):
        with db() as c:
            spool_or_404(c, id)
            rows = c.execute(
                'SELECT u.grams,u.cost,u.approx,u.source,u.created_at,u.job_id,j.name AS print_name,j.printer_name '
                'FROM filament_usage u LEFT JOIN print_jobs j ON u.job_id=j.id WHERE u.spool_id=? '
                'ORDER BY u.created_at DESC LIMIT 100',
                (id,),
            ).fetchall()
        return jsonify(usage=[{**dict(r), 'approx': bool(r['approx'])} for r in rows])

    @app.put('/api/print-jobs/<id>/filament')
    def correct_usage(id):
        """The owner says what a print used. 'skip' leaves the figures and stops asking."""
        p = payload()
        with db() as c:
            job = c.execute('SELECT * FROM print_jobs WHERE id=?', (id,)).fetchone()
            if not job:
                abort(404, 'Print not found.')
            if job['state'] in ('printing', 'paused'):
                raise ValueError('This print is still running. Forma records its filament when it ends.')
            if p.get('skip') is not True:
                items = p.get('items')
                if not isinstance(items, list) or len(items) > MAX_ROWS:
                    raise ValueError('List the spools this print used.')
                old = {r['id']: dict(r) for r in c.execute('SELECT * FROM filament_usage WHERE job_id=?', (id,))}
                c.execute('DELETE FROM filament_usage WHERE job_id=?', (id,))
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError('List the spools this print used.')
                    grams = number(item.get('grams'), 'Enter how many grams each spool lost.', 0.01)
                    was = old.get(item.get('id')) if isinstance(item.get('id'), str) else None
                    same = was and abs(was['grams'] - grams) < 0.05
                    spool = None
                    if item.get('spool_id'):
                        found = filament.spools(c, 's.id=?', (str(item['spool_id']),))
                        if not found:
                            raise ValueError('Choose one of your spools.')
                        spool = found[0]
                    row = {
                        'grams': grams,
                        'approx': was['approx'] if same else 0,
                        'source': was['source'] if same else 'owner',
                        'slot': was['slot'] if was else '',
                        'name': was['name'] if was else '',
                        'color': was['color'] if was else '',
                    }
                    filament.add_usage(c, id, spool, row, job['ended_at'] or now())
            c.execute('UPDATE print_jobs SET weighed=1 WHERE id=?', (id,))
            app.extensions['resync_print_log'](c, id)
        return jsonify(ok=True)

    return filament
