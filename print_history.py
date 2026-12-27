"""Print history recorded from live printer status.

A recorder looks at every connected printer every few seconds and keeps one row per
print: when it ran, how it ended, the filament used and a last camera picture. It also
moves the matching plate on the project board and hands events to alerts.py. It only
reads what printers report; nothing here sends anything to a printer.
"""

import json
import re
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone

from flask import abort, jsonify, request, send_file, send_from_directory

from catalog_tools import text
from printer_status import ACTIVE_STATES, HMS_KNOWN_TEXT
from projects import move_plate, reference, set_printed
from spools import loaded_slots, slot_key

POLL_SECONDS = 5
PHOTO_FOLDER = 'print-photos'
MAX_PHOTOS = 1000
MAX_PHOTO_BYTES = 5_000_000
OPEN_STATES = ('printing', 'paused')
END_STATES = ('success', 'failed', 'cancelled', 'unknown')
CANCEL_CODES = ('0300_400C', '0500_400E')
SETTLE = 180  # seconds in which a new print's name and progress may still be left over from the last one
GAP = 120  # seconds without news after which Forma can no longer be sure nothing was missed
FAIL_WAIT = 10  # seconds a failure waits for the printer to say it was only cancelled
GIVE_UP = 3 * 86400  # an open print with no news for this long is closed as unknown
OLD_NEWS = 12 * 3600  # an ending discovered later than this is recorded without an alert
ERROR_REPEAT = 3600  # seconds before the same printer message may alert again
PLATE_FRESH = 3600  # how recently a plate must have been moved to Printing to match without a name
FILE_TYPES = re.compile(r'\.(gcode|3mf|stl|step|stp|obj|zip)$')
# Names CAD programs hand out by themselves say nothing about which model a part is from.
COMMON_PART = re.compile(
    r'^(assembly|body|component|compound|cube|cylinder|mesh|model|object|part|shape|solid|untitled)?[\s\d]*$'
)
PLATE_SUFFIX = re.compile(r'[\s_\-–—(]*plate[\s_\-]*\d+\)?$')


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def duration(minutes):
    minutes = max(0, round(minutes))
    h, m = divmod(minutes, 60)
    return (f'{h}h {m}m' if m else f'{h}h') if h else f'{m}m'


def plain_name(value, plate=True):
    """A name reduced to what should match: no folder, file type, punctuation or, optionally, plate number."""
    value = str(value or '').lower().replace('\\', '/').rsplit('/', 1)[-1].strip()
    while FILE_TYPES.search(value):
        value = FILE_TYPES.sub('', value)
    if not plate:
        value = PLATE_SUFFIX.sub('', value) or value
    return re.sub(r'[\W_]+', ' ', value).strip()


def observe(status, facts):
    """The few things the recorder needs from one printer's status."""
    job = status['job']
    trays = [t for u in status['ams']['units'] for t in u['trays']]
    if status['ams']['external']:
        trays.append(status['ams']['external'])
    feeding = [t for t in trays if (t['unit'], t['id']) in facts['feeding'] and not t['empty']]
    return {
        **facts,
        'state': status['state'],
        'stage': status['stage'],
        'name': (job['name'] or '')[:300],
        'file': (job['file'] or '')[:300],
        'percent': job['percent'],
        'remaining': job['remaining_minutes'],
        'layer': job['layer'],
        'layers': job['total_layers'],
        'filaments': [{'name': t['name'] or t['material'], 'color': t['color']} for t in feeding],
        'fed': [slot_key(t['unit'], t['id']) for t in feeding],
        'slots': loaded_slots(status, facts['tags']),
        'print_error_now': status['errors']['print_error'],
        'hms': status['errors']['hms'],
    }


def is_calibration(obs):
    """The printer's own calibration runs look like prints but are not the owner's."""
    # A real name wins over a file left over from an earlier calibration: missing a print is worse.
    return obs['name'].lower().startswith('auto_cali') or (not obs['name'] and obs['file'].startswith('/usr/'))


def number_in_name(value):
    """The plate number at the end of a name such as "Gear set_plate_2", or None."""
    found = PLATE_SUFFIX.search(FILE_TYPES.sub('', FILE_TYPES.sub('', str(value or '').lower().strip())))
    return int(re.search(r'\d+', found[0])[0]) if found else None


def running_prints(c, without=None):
    """{plate id: how many prints of it are running now}"""
    return dict(
        c.execute(
            "SELECT plate_id,count(*) FROM print_jobs WHERE plate_id IS NOT NULL AND state IN ('printing','paused') "
            'AND id IS NOT ? GROUP BY plate_id',
            (without,),
        ).fetchall()
    )


def part_names(value):
    """How Orca may write a part's name as a file name: without accents, and cut at the last dot."""
    value = unicodedata.normalize('NFKD', str(value or '')).encode('ascii', 'ignore').decode()
    return {name for name in (plain_name(value), plain_name(value.rsplit('.', 1)[0])) if name}


def find_plate(c, printer_id, job_name, running, started=None, number=None, model_id=None, first_part=None):
    """The one plate a print clearly belongs to, or None. A wrong guess is worse than none."""
    number = number or number_in_name(job_name)
    rows = [
        dict(r)
        for r in c.execute(
            'SELECT pl.*,f.name AS file_name,m.title AS model_title FROM plates pl '
            'JOIN projects pr ON pl.project_id=pr.id LEFT JOIN files f ON pl.file_id=f.id '
            "LEFT JOIN models m ON pl.model_id=m.id WHERE pr.archived=0 AND pl.stage!='Done' "
            'AND (pl.printer_id IS NULL OR pl.printer_id=?) ORDER BY pl.position,pl.created_at',
            (printer_id,),
        )
        # A card for plate 2 of a file is only ever plate 2.
        # Every copy still to print can run at the same time, on different printers.
        if running.get(r['id'], 0) < r['copies'] - r['copies_done']
        and (not r['file_plate'] or not number or r['file_plate'] == number)
    ]

    def best_of(matches):
        def rank(r):
            return (r['printer_id'] != printer_id, order.index(r['stage']))

        best = min(rank(r) for r in matches)
        matches = [r for r in matches if rank(r) == best]
        # Several copies of one plate are interchangeable; different plates are not.
        return matches[0] if len({(r['project_id'], r['title']) for r in matches}) == 1 else None

    order = ('Printing', 'Queued', 'Ready', 'Backlog', 'Failed')  # A failed plate printed again counts.
    exact = [r for r in rows if number and r['file_plate'] == number]
    job, base = plain_name(job_name), plain_name(job_name, plate=False)
    if exact and job:
        # The number already agrees, so any sign of the right file, model or plate name will do.
        def related(r):
            own = plain_name(re.sub(r'^plate \d+( – )?', '', r['title'], flags=re.I))
            names = [n for n in (plain_name(r['file_name'], False), plain_name(r['model_title'], False)) if n]
            return (
                (model_id and r['model_id'] == model_id)
                or base in names
                or (own and own == job)
                or any(job.startswith(n + ' ') for n in names)
            )

        matches = [r for r in exact if related(r)]
        if matches:
            return best_of(matches)
    for field, plate_number in (
        ('title', True),
        ('file_name', True),
        ('title', False),
        ('file_name', False),
        ('model_title', False),
    ):
        wanted = plain_name(job_name, plate_number)
        if not wanted:
            continue
        matches = [
            r
            for r in rows
            if r[field]
            and plain_name(r[field], plate_number) == wanted
            # Without a number, a file or model name fits every one of its plates alike.
            and (not r['file_plate'] or field == 'title')
        ]
        if matches:
            return best_of(matches)
    if first_part and not number and job and not COMMON_PART.match(job):
        # Snapmaker Orca names a plate's file after its first part and leaves out the plate's number.
        matches = [
            r
            for r in rows
            if r['file_plate']
            and (not model_id or r['model_id'] == model_id)
            and part_names(job_name) & part_names(first_part(c, r))
        ]
        if matches:
            return best_of(matches) if len({(r['file_id'], r['file_plate']) for r in matches}) == 1 else None
    if started is not None:
        # No name matched, but the owner just put exactly one plate on this printer.
        moved = [
            r
            for r in rows
            if r['stage'] == 'Printing'
            and r['id'] not in running
            and r['printer_id'] == printer_id
            and epoch(r['updated_at']) >= started - PLATE_FRESH
        ]
        if len(moved) == 1:
            return moved[0]
    return None


def find_model(c, job_name):
    """The one model whose title or file has this name, or that the owner linked it to before."""
    known = plain_name(job_name, False)
    if known:
        for name, model_id in c.execute(
            'SELECT name,model_id FROM print_jobs WHERE model_id IS NOT NULL ORDER BY started_at DESC LIMIT 1000'
        ):
            if plain_name(name, False) == known:
                return model_id
    for plate_number in (True, False):
        wanted = plain_name(job_name, plate_number)
        if not wanted:
            continue
        for query in (
            "SELECT model_id,name FROM files WHERE kind='model'",
            'SELECT id,title FROM models',
        ):
            found = {id for id, name in c.execute(query) if plain_name(name, plate_number) == wanted}
            if found:
                return found.pop() if len(found) == 1 else None
    return None


def count_print(c, plate, job, stamp, otherwise):
    """One more copy of this plate is printed; otherwise is where it waits for the rest."""
    job['counted'] = 1
    c.execute('UPDATE print_jobs SET counted=1 WHERE id=?', (job['id'],))
    set_printed(c, plate, plate['copies_done'] + 1, stamp, otherwise)


def recount(c, job, stamp):
    """The owner corrected a print's result: its plate's count follows."""
    plate = c.execute('SELECT * FROM plates WHERE id=?', (job['plate_id'],)).fetchone()
    if not plate:
        return
    waiting = None if plate['id'] in running_prints(c, job['id']) else 'Ready'
    if job['state'] == 'success' and not job['counted'] and plate['stage'] != 'Done':
        count_print(c, plate, job, stamp, waiting if plate['stage'] in ('Failed', 'Printing') else None)
    elif job['state'] != 'success' and job['counted']:
        c.execute('UPDATE print_jobs SET counted=0 WHERE id=?', (job['id'],))
        if plate['stage'] == 'Done' and plate['copies_done'] < plate['copies']:
            # The owner ticked the whole plate; that still stands.
            c.execute('UPDATE plates SET copies_done=max(copies_done-1,0) WHERE id=?', (plate['id'],))
            return
        back = None  # A plate that was not finished yet stays where it is.
        if plate['stage'] == 'Done':
            back = 'Printing' if not waiting else 'Failed' if job['state'] == 'failed' else 'Ready'
        set_printed(c, plate, plate['copies_done'] - 1, stamp, back)


def sync_model_log(c, job, stamp):
    """Keep the model page's print history in step with this print."""
    if job['log_id']:
        c.execute('DELETE FROM print_logs WHERE id=?', (job['log_id'],))
    log_id = None
    used = c.execute(
        'SELECT name,grams FROM filament_usage WHERE job_id=? ORDER BY grams DESC', (job['id'],)
    ).fetchall()
    filament = [f'{u["name"] or "Filament"} ({u["grams"]:.0f} g)' for u in used if u['grams'] >= 0.5] or [
        f['name'] for f in json.loads(job['filaments']) if f.get('name')
    ]
    if job['model_id'] and job['state'] in ('success', 'failed'):
        log_id = str(uuid.uuid4())
        minutes = (epoch(job['ended_at']) - epoch(job['started_at'])) / 60
        note = 'Recorded automatically · ' + ('about ' if job['approx'] else '') + duration(minutes)
        if job['state'] == 'failed' and job['percent'] is not None:
            note += f' · stopped at {job["percent"]}%'
        if job['notes']:
            note += '\n' + job['notes']
        c.execute(
            'INSERT INTO print_logs(id,model_id,printer_id,printer_name,printed_on,filament,settings,result,notes,photo_id,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?,NULL,?)',
            (
                log_id,
                job['model_id'],
                job['printer_id'],
                job['printer_name'],
                datetime.fromtimestamp(epoch(job['ended_at'])).date().isoformat(),
                ', '.join(filament)[:300],
                '',
                'Success' if job['state'] == 'success' else 'Failed',
                note,
                stamp,
            ),
        )
    c.execute('UPDATE print_jobs SET log_id=? WHERE id=?', (log_id, job['id']))


class PrintRecorder:
    def __init__(self, db, monitor, alerts, cameras, folder, filament, clock=time.time, first_part=None):
        self.db, self.monitor, self.alerts, self.cameras = db, monitor, alerts, cameras
        self.folder, self.filament = folder, filament
        self.first_part = first_part  # callable(c, plate) -> the name of its first part
        self.clock = clock
        self.matched = set()  # job ids already looked up on the board
        self.failing = {}  # job id -> when the failure was first seen
        self.watch = {}  # printer id -> what has been seen and alerted
        self.written = {}  # job id -> (when, values) last saved, so quiet printers cause no writes
        self.stopping = threading.Event()
        self.thread = None
        self.log = lambda message: print(message, flush=True)

    # --- Thread ---

    def start(self):
        if self.thread:
            return
        self.thread = threading.Thread(target=self.loop, name='forma-print-recorder', daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()

    def loop(self):
        failed = False
        while not self.stopping.wait(POLL_SECONDS):
            try:
                self.tick()
                failed = False
            except Exception as exc:
                if not failed:  # Once per streak, not every five seconds.
                    self.log('Print history could not be updated: ' + type(exc).__name__)
                failed = True

    def tick(self):
        now = self.clock()
        for row in self.monitor.rows():
            with self.monitor.lock:
                conn = self.monitor.connections.get(row['id'])
            facts = conn.job_facts() if conn else None
            if facts is None:
                continue
            status = conn.snapshot()[1]
            if status and status['state']:
                self.record(row, observe(status, facts), now)
        self.close_abandoned(now)

    # --- One printer, one look ---

    def open_job(self, c, printer_id):
        row = c.execute(
            "SELECT * FROM print_jobs WHERE printer_id=? AND state IN ('printing','paused') ORDER BY started_at DESC",
            (printer_id,),
        ).fetchone()
        return dict(row) if row else None

    def record(self, printer, obs, now):
        events = []  # (event, job, message) collected here and sent after the transaction
        with self.db() as c:
            asked = self.filament.slots.watch(c, printer['id'], obs['slots'], iso(now))
            address = self.filament.settings(c)['address']
            job = self.open_job(c, printer['id'])
            paused_before = bool(job and job['state'] == 'paused')
            if obs['state'] in ACTIVE_STATES and not is_calibration(obs):
                if job and self.is_another_print(job, obs, now):
                    self.finish(c, job, self.missed_result(job, obs), now, events)
                    job = None
                if job:
                    self.failing.pop(job['id'], None)
                    self.progress(c, job, obs, now)
                elif obs['name'] or obs['file']:
                    job = self.begin(c, printer, obs, now)
            elif job and obs['state'] not in ACTIVE_STATES:
                self.ending(c, job, obs, now, events)
        if asked:
            reported = [' · '.join(filter(None, (s['label'], s['name'] or s['material']))) for s in asked]
            events.append(('spool', None, '\n'.join(reported), address and address + '/filament'))
        self.printer_events(printer, job, obs, now, paused_before, events)
        for event, item, message, url in events:
            self.announce(event, item, printer, message, url, now)

    def is_another_print(self, job, obs, now):
        if now - epoch(job['started_at']) < SETTLE and now - epoch(job['last_seen_at']) < GAP:
            return False  # Name and progress are still settling.
        if obs['task'] and job['task'] and obs['task'] != job['task']:
            return True
        name = obs['name'] or obs['file']
        if name and plain_name(name) != plain_name(job['name']):
            return True
        if obs['plate'] and job['plate_number'] and obs['plate'] != job['plate_number']:
            return True  # The next plate of the same project.
        # The same file again, after a gap in which the first run must have ended.
        gap = now - epoch(job['last_seen_at']) > GAP
        return bool(gap and obs['percent'] is not None and (job['percent'] or 0) > obs['percent'] + 10)

    def missed_result(self, job, obs):
        """How a print ended when a different one is already running."""
        return self.latched_end(job, obs) or 'unknown'

    def latched_end(self, job, obs):
        since = epoch(job['started_at'])
        code, at = obs['print_error']
        if code in CANCEL_CODES and at >= since:
            return 'cancelled'
        state, at = obs['end']
        if state and at >= since:
            return {'FINISH': 'success', 'CANCELLED': 'cancelled'}.get(state, 'failed')
        return None

    def begin(self, c, printer, obs, now):
        started, approx = now, 0
        # Seen idle a moment ago: this is the start, even if the old progress is still showing.
        watched = now - self.watch.get(printer['id'], {}).get('at', float('-inf')) < GAP
        if not watched and (obs['percent'] or 0) > 1 and obs['state'] != 'PREPARE':
            # Forma joined part-way through. Some printers report when they started.
            reported = obs['started'] or 0
            if now - 14 * 86400 < reported <= now:
                started = reported
            else:
                approx = 1
        job = {
            'id': str(uuid.uuid4()),
            'printer_id': printer['id'],
            'printer_name': printer['name'],
            'name': obs['name'] or plain_name(obs['file']) or 'Untitled print',
            'task': obs['task'],
            'plate_number': obs['plate'],
            'state': 'paused' if obs['state'] == 'PAUSE' else 'printing',
            'started_at': iso(started),
            'ended_at': None,
            'approx': approx,
            'last_seen_at': iso(now),
            'percent': 0 if watched else obs['percent'],
            'remaining': obs['remaining'],
            'layer': obs['layer'],
            'layers': obs['layers'],
            'filaments': '[]',
            'feeds': '{}',
            'weighed': 0,
            'error': '',
            'notes': '',
            'plate_id': None,
            'model_id': None,
            'log_id': None,
            'photo': 0,
        }
        c.execute(
            'INSERT INTO print_jobs(' + ','.join(job) + ') VALUES (' + ','.join('?' * len(job)) + ')',
            tuple(job.values()),
        )
        self.match_once(c, job, obs, now)
        return job

    def match_once(self, c, job, obs, now):
        """Look for the plate when printing really begins; until then the name may be the last print's."""
        if obs['state'] != 'PREPARE' and job['id'] not in self.matched:
            self.matched.add(job['id'])
            self.match(c, job, now)

    def match(self, c, job, now, ending=False):
        """Link the print to its plate and model, and move the plate to Printing."""
        job['model_id'] = job['model_id'] or find_model(c, job['name'])
        if not job['plate_id'] and self.alerts.settings()['auto_board']:
            running = running_prints(c)
            plate = find_plate(
                c,
                job['printer_id'],
                job['name'],
                running,
                epoch(job['started_at']),
                job['plate_number'],
                job['model_id'],
                self.first_part,
            )
            # A finished print only claims a plate the owner had already put on the printer,
            # or whose number in the file is the one that was printed.
            sure = plate and plate['file_plate'] and plate['file_plate'] == job['plate_number']
            if plate and (not ending or sure or plate['stage'] == 'Printing'):
                job['plate_id'] = plate['id']
                job['model_id'] = job['model_id'] or plate['model_id']
                job['plate_number'] = job['plate_number'] or plate['file_plate']
                if plate['stage'] != 'Printing':
                    move_plate(c, plate, 'Printing', iso(now))
                # Several copies may be spread over printers, so they are not tied to the first one.
                if not plate['printer_id'] and plate['copies'] == 1:
                    c.execute('UPDATE plates SET printer_id=? WHERE id=?', (job['printer_id'], plate['id']))
        c.execute(
            'UPDATE print_jobs SET plate_id=?,model_id=?,plate_number=? WHERE id=?',
            (job['plate_id'], job['model_id'], job['plate_number'], job['id']),
        )

    def progress(self, c, job, obs, now):
        settling = now - epoch(job['started_at']) < SETTLE
        name = obs['name'] or job['name']
        number = obs['plate'] or job['plate_number']
        # Early on, late details replace what was left over from the last print.
        renamed = settling and (name != job['name'] or number != job['plate_number'])
        if renamed:
            if job['plate_id'] and (name != job['name'] or (job['plate_number'] and number != job['plate_number'])):
                # The plate was picked from leftovers: put it back and look again.
                wrong = c.execute('SELECT * FROM plates WHERE id=?', (job['plate_id'],)).fetchone()
                if wrong and wrong['stage'] == 'Printing' and wrong['id'] not in running_prints(c, job['id']):
                    move_plate(c, wrong, 'Ready', iso(now))
                job['plate_id'] = job['model_id'] = None
            job['name'], job['plate_number'] = name, number
            job['task'] = obs['task'] or job['task']
        elif obs['task'] and not job['task']:
            job['task'] = obs['task']
        filaments, feeds = json.loads(job['filaments']), json.loads(job['feeds'])
        if obs['state'] == 'RUNNING' and obs['percent'] is not None:
            filaments += [f for f in obs['filaments'] if f not in filaments]
            feeds = self.filament.feed(feeds, obs)
        job.update(
            state='paused' if obs['state'] == 'PAUSE' else 'printing',
            percent=obs['percent'] if obs['percent'] is not None else job['percent'],
            remaining=obs['remaining'],
            layer=obs['layer'],
            layers=obs['layers'],
            filaments=json.dumps(filaments[:32]),
            feeds=json.dumps(feeds),
            last_seen_at=iso(now),
        )
        values = tuple(job[k] for k in ('name', 'plate_number', 'task', 'state', 'percent', 'filaments', 'feeds'))
        when, saved = self.written.get(job['id'], (0, None))
        if values != saved or now - when >= 60:
            self.written[job['id']] = (now, values)
            c.execute(
                'UPDATE print_jobs SET name=?,plate_number=?,task=?,state=?,percent=?,remaining=?,layer=?,layers=?,filaments=?,feeds=?,last_seen_at=? WHERE id=?',
                (
                    job['name'],
                    job['plate_number'],
                    job['task'],
                    job['state'],
                    job['percent'],
                    job['remaining'],
                    job['layer'],
                    job['layers'],
                    job['filaments'],
                    job['feeds'],
                    job['last_seen_at'],
                    job['id'],
                ),
            )
        if renamed and not job['plate_id']:
            self.matched.discard(job['id'])
        self.match_once(c, job, obs, now)

    def ending(self, c, job, obs, now, events):
        """The printer is no longer printing: decide how the open print ended."""
        name = obs['name'] or obs['file']
        other = bool(name and plain_name(name) != plain_name(job['name'])) or bool(
            obs['task'] and job['task'] and obs['task'] != job['task']
        )
        if obs['plate'] and job['plate_number'] and obs['plate'] != job['plate_number']:
            other = True
        if other and now - epoch(job['last_seen_at']) > GAP:
            result = 'unknown'  # Something else ran, and ended, while Forma was not looking.
        else:
            result = self.latched_end(job, obs) or {'FINISH': 'success', 'FAILED': 'failed'}.get(
                obs['state'], 'unknown'
            )
        if result == 'failed':
            # A cancelled print also reports FAILED; the reason can arrive a moment later.
            first = self.failing.setdefault(job['id'], now)
            if now - first < FAIL_WAIT:
                return
        self.finish(c, job, result, now, events, obs)

    def finish(self, c, job, result, now, events, obs=None):
        self.failing.pop(job['id'], None)
        self.written.pop(job['id'], None)
        self.matched.discard(job['id'])
        seen = epoch(job['last_seen_at'])
        ended = now
        if now - seen > GAP:
            # The ending was missed. Best estimate: the time left when the print was last seen.
            job['approx'] = 1
            ended = min(now, seen + (job['remaining'] or 0) * 60)
        job['state'] = result
        job['ended_at'] = iso(max(ended, epoch(job['started_at'])))
        if result == 'success':
            job['percent'] = 100
        if result == 'failed' and obs:
            code, at = obs['print_error']
            if code and at >= epoch(job['started_at']) and now - at < 600:
                job['error'] = code
        if not job['plate_id'] and result != 'unknown':
            self.match(c, job, now, ending=True)
        c.execute(
            'UPDATE print_jobs SET state=?,ended_at=?,approx=?,percent=?,error=? WHERE id=?',
            (job['state'], job['ended_at'], job['approx'], job['percent'], job['error'], job['id']),
        )
        stage = {'success': 'Done', 'failed': 'Failed', 'cancelled': 'Ready'}.get(result)
        if job['plate_id'] and stage and self.alerts.settings()['auto_board']:
            plate = c.execute('SELECT * FROM plates WHERE id=?', (job['plate_id'],)).fetchone()
            # Only if it is still where Forma left it: a plate the owner moved stays put.
            if plate and plate['stage'] == 'Printing':
                # Another copy may still be printing elsewhere.
                stage = 'Printing' if plate['id'] in running_prints(c, job['id']) else stage
                if result == 'success':
                    count_print(c, plate, job, iso(now), 'Printing' if stage == 'Printing' else 'Ready')
                elif stage != 'Printing':
                    move_plate(c, plate, stage, iso(now))
        low = self.filament.settle(c, job, iso(now))
        sync_model_log(c, job, iso(now))
        if result in ('success', 'failed'):
            minutes = (epoch(job['ended_at']) - epoch(job['started_at'])) / 60
            message = ('about ' if job['approx'] else '') + duration(minutes)
            if result == 'failed':
                message = f'Stopped at {job["percent"] or 0}% after ' + message
                if job['error']:
                    message += f' · error {job["error"]}'
            events.append(('finished' if result == 'success' else 'failed', job, message, ''))
        for spool in low:
            events.append(('low', spool, f'{spool["left_grams"]:.0f} g left', ''))

    def close_abandoned(self, now):
        """Prints on removed printers, or printers not heard from for days, end as unknown."""
        with self.db() as c:
            rows = c.execute(
                "SELECT * FROM print_jobs WHERE state IN ('printing','paused') AND (printer_id IS NULL OR last_seen_at<?)",
                (iso(now - GIVE_UP),),
            ).fetchall()
            for row in rows:
                self.finish(c, dict(row), 'unknown', now, [])

    # --- Alerts ---

    def printer_events(self, printer, job, obs, now, paused_before, events):
        """Pauses and serious printer messages. Each must be seen twice, so a flicker is ignored."""
        # Codes with a known explanation are harmless, whatever severity the number claims.
        serious = {
            h['code']: h
            for h in obs['hms']
            if h['severity'] in ('fatal', 'serious') and h['code'] not in HMS_KNOWN_TEXT
        }
        first = printer['id'] not in self.watch
        w = self.watch.setdefault(printer['id'], {'pause': 0, 'codes': {}, 'alerted': {}})
        w['at'] = now
        # What was already there when Forma started is not news.
        w['codes'] = {code: 9 if first else w['codes'].get(code, 0) + 1 for code in serious}
        if obs['state'] != 'PAUSE' or not job:
            w['pause'] = 0
        else:
            w['pause'] = 9 if first and paused_before else w['pause'] + 1
        new = [
            code
            for code, times in w['codes'].items()
            if times == 2 and now - w['alerted'].get(code, float('-inf')) > ERROR_REPEAT
        ]
        if w['pause'] == 2:
            reasons = [serious[code]['module'] + ' message ' + code for code in serious]
            if obs['print_error_now']:
                reasons.insert(0, 'error ' + obs['print_error_now']['code'])
            message = ' · '.join([obs['stage'] or 'Paused', f'{obs["percent"] or 0}% done', *reasons[:3]])
            events.append(('paused', job, message, next((serious[c]['url'] for c in serious), '')))
            for code in serious:
                w['alerted'][code] = now
        elif new and not any(e[0] == 'failed' for e in events):
            h = serious[new[0]]
            message = f'{h["module"]} reports a {h["severity"]} problem · {h["code"]}'
            if len(new) > 1:
                message += f' and {len(new) - 1} more'
            events.append(('error', None, message, h['url']))
            for code in new:
                w['alerted'][code] = now

    def announce(self, event, job, printer, message, url, now):
        if event == 'low':
            alert = {'event': event, 'title': job['label'] + ' is running low', 'message': message, 'url': url}
            self.alerts.run(lambda: self.alerts.deliver(alert) if self.alerts.wants(event) else None)
            return
        if event == 'spool':
            title = f'Which spool is in {printer["name"]}?'
            alert = {'event': event, 'title': title, 'message': message, 'url': url}
            self.alerts.run(lambda: self.alerts.deliver(alert) if self.alerts.wants(event) else None)
            return
        late = bool(job and job['ended_at'] and now - epoch(job['ended_at']) > OLD_NEWS)
        # A picture taken well after the end may show an empty plate, or someone's hand.
        fresh = not (job and job['ended_at']) or now - epoch(job['ended_at']) < 600
        ended = event in ('finished', 'failed')
        titles = {'finished': 'finished', 'failed': 'failed', 'paused': 'is paused'}
        title = f'{job["name"]} {titles[event]}' if job else f'{printer["name"]} needs attention'
        if job:
            message = printer['name'] + ' · ' + message
        alert = {'event': event, 'title': title, 'message': message, 'url': url}
        job_id = job['id'] if job else None

        def work():
            send = self.alerts.wants(event) and not late
            photo = self.take_photo(printer) if fresh and (ended or send) else None
            if photo and ended:
                self.save_photo(job_id, photo)
            if send:
                self.alerts.deliver(alert, photo)

        self.alerts.run(work)

    def take_photo(self, printer):
        try:
            status = self.monitor.status(printer).get('status') or {}
            frame = self.cameras.snapshot(printer, status.get('camera'))
        except Exception:
            return None  # No camera is no reason to lose the alert.
        return frame if frame and frame[:2] == b'\xff\xd8' and len(frame) <= MAX_PHOTO_BYTES else None

    def save_photo(self, job_id, photo):
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.folder / (job_id + '.jpg')
        partial = target.with_suffix('.part')
        partial.write_bytes(photo)
        partial.replace(target)
        with self.db() as c:
            if not c.execute('UPDATE print_jobs SET photo=1 WHERE id=?', (job_id,)).rowcount:
                target.unlink(missing_ok=True)  # The entry was removed meanwhile.
            old = [
                r[0]
                for r in c.execute(
                    'SELECT id FROM print_jobs WHERE photo=1 ORDER BY started_at DESC LIMIT -1 OFFSET ?', (MAX_PHOTOS,)
                )
            ]
            for id in old:
                c.execute('UPDATE print_jobs SET photo=0 WHERE id=?', (id,))
                (self.folder / (id + '.jpg')).unlink(missing_ok=True)


def register_print_history(app, db, data):
    folder = data / PHOTO_FOLDER
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS print_jobs(id TEXT PRIMARY KEY,printer_id TEXT REFERENCES printers(id) ON DELETE SET NULL,printer_name TEXT NOT NULL,name TEXT NOT NULL,task TEXT NOT NULL DEFAULT '',state TEXT NOT NULL,started_at TEXT NOT NULL,ended_at TEXT,approx INTEGER NOT NULL DEFAULT 0,last_seen_at TEXT NOT NULL,percent INTEGER,remaining INTEGER,layer INTEGER,layers INTEGER,filaments TEXT NOT NULL DEFAULT '[]',error TEXT NOT NULL DEFAULT '',notes TEXT NOT NULL DEFAULT '',plate_id TEXT REFERENCES plates(id) ON DELETE SET NULL,model_id TEXT REFERENCES models(id) ON DELETE SET NULL,log_id TEXT REFERENCES print_logs(id) ON DELETE SET NULL,photo INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS print_jobs_started ON print_jobs(started_at);
        CREATE INDEX IF NOT EXISTS print_jobs_state ON print_jobs(state);
        ''')
    recorder = PrintRecorder(
        db,
        app.extensions['printer_monitor'],
        app.extensions['alerts'],
        app.extensions['camera_hub'],
        folder,
        app.extensions['filament'],
        first_part=app.extensions['plate_first_part'],
    )
    recorder.log = lambda message: app.logger.warning(message)
    app.extensions['print_recorder'] = recorder
    filament = recorder.filament

    def resync(c, id):
        sync_model_log(c, stored(c, id), iso(time.time()))

    app.extensions['resync_print_log'] = resync

    def stored(c, id):
        row = c.execute('SELECT * FROM print_jobs WHERE id=?', (id,)).fetchone()
        if not row:
            abort(404, 'Print not found.')
        return dict(row)

    @app.get('/history')
    def history_page():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/print-jobs')
    def print_jobs():
        where, args = ['1=1'], []
        if request.args.get('printer'):
            where.append('j.printer_id=?')
            args.append(request.args['printer'])
        if request.args.get('days'):
            days = request.args.get('days', type=int)
            if not days or not 1 <= days <= 3650:
                raise ValueError('Choose a number of days from 1 to 3650.')
            where.append('j.started_at>=?')
            args.append((datetime.now(timezone.utc) - timedelta(days=days)).isoformat())
        limit = min(max(request.args.get('limit', 50, type=int), 1), 200)
        offset = max(request.args.get('offset', 0, type=int), 0)
        with db() as c:
            # The totals cover the printer and period chosen, whichever result is listed.
            totals = c.execute(
                "SELECT count(*) AS prints,COALESCE(sum(j.state='success'),0) AS success,COALESCE(sum(j.state='failed'),0) AS failed,"
                "COALESCE(sum(j.state='cancelled'),0) AS cancelled,"
                'COALESCE(sum((julianday(j.ended_at)-julianday(j.started_at))*1440),0) AS minutes '
                'FROM print_jobs j WHERE ' + ' AND '.join(where),
                args,
            ).fetchone()
            used = filament.total_used(
                c, 'u.job_id IN (SELECT j.id FROM print_jobs j WHERE ' + ' AND '.join(where) + ')', args
            )
            energy = app.extensions['energy']
            used |= energy.total_used(c, ' AND '.join(where), args)
            result = request.args.get('result', '')
            if result:
                if result not in END_STATES + ('open',):
                    raise ValueError('Choose a print result.')
                wanted = OPEN_STATES if result == 'open' else (result,)
                where.append('j.state IN (' + ','.join('?' * len(wanted)) + ')')
                args += wanted
            rows = c.execute(
                'SELECT j.*,p.title AS plate_title,pr.name AS project_name,m.title AS model_title FROM print_jobs j '
                'LEFT JOIN plates p ON j.plate_id=p.id LEFT JOIN projects pr ON p.project_id=pr.id '
                'LEFT JOIN models m ON j.model_id=m.id WHERE '
                + ' AND '.join(where)
                + ' ORDER BY j.started_at DESC,j.id LIMIT ? OFFSET ?',
                (*args, limit + 1, offset),
            ).fetchall()
            usage = filament.usage_of(c, [r['id'] for r in rows[:limit]]) if rows else {}
            power = energy.usage_of(c, [r['id'] for r in rows[:limit]])
            currency = filament.settings(c)['currency']
        jobs = []
        for row in rows[:limit]:
            job = dict(row)
            for key in ('task', 'log_id', 'last_seen_at', 'counted', 'feeds', 'weighed'):
                del job[key]
            job['usage'] = usage[job['id']]
            job['energy'] = power.get(job['id'])
            job['filaments'] = json.loads(job['filaments'])
            job['approx'], job['photo'] = bool(job['approx']), bool(job['photo'])
            end = epoch(job['ended_at']) if job['ended_at'] else time.time()
            job['minutes'] = max(0, round((end - epoch(job['started_at'])) / 60))
            jobs.append(job)
        summary = {**dict(totals), 'minutes': round(totals['minutes']), **used, 'currency': currency}
        judged = summary['success'] + summary['failed']
        summary['success_rate'] = round(100 * summary['success'] / judged) if judged else None
        return jsonify(jobs=jobs, more=len(rows) > limit, summary=summary)

    def tick_plate(c, job):
        """The owner just said which model a print was; if its plate is waiting on the board, that is one copy done."""
        if not (job['model_id'] and job['plate_number'] and app.extensions['alerts'].settings()['auto_board']):
            return
        rows = c.execute(
            'SELECT pl.* FROM plates pl JOIN projects pr ON pl.project_id=pr.id '
            "WHERE pr.archived=0 AND pl.model_id=? AND pl.file_plate=? AND pl.stage!='Done'",
            (job['model_id'], job['plate_number']),
        ).fetchall()
        if len(rows) == 1:
            plate = rows[0]
            job['plate_id'] = plate['id']
            c.execute('UPDATE print_jobs SET plate_id=? WHERE id=?', (plate['id'], job['id']))
            alone = plate['stage'] in ('Failed', 'Printing') and plate['id'] not in running_prints(c)
            count_print(c, plate, job, iso(time.time()), 'Ready' if alone else None)

    @app.patch('/api/print-jobs/<id>')
    def edit_print_job(id):
        p = request.get_json()
        if not isinstance(p, dict):
            raise ValueError('Send the changes as an object.')
        with db() as c:
            job = stored(c, id)
            corrected = 'state' in p and p['state'] != job['state']
            if corrected:
                if job['state'] in OPEN_STATES:
                    raise ValueError('This print is still running. Forma records the result when it ends.')
                if p['state'] not in END_STATES:
                    raise ValueError('Choose a print result.')
                job['state'] = p['state']
            if 'model_id' in p:
                job['model_id'] = reference(p['model_id'])
                if job['model_id'] and not c.execute('SELECT id FROM models WHERE id=?', (job['model_id'],)).fetchone():
                    raise ValueError('Choose a model from your library.')
            if 'notes' in p:
                job['notes'] = text(p['notes'], 5000)
            c.execute(
                'UPDATE print_jobs SET state=?,model_id=?,notes=? WHERE id=?',
                (job['state'], job['model_id'], job['notes'], id),
            )
            if corrected and job['plate_id'] and app.extensions['alerts'].settings()['auto_board']:
                recount(c, job, iso(time.time()))
            if 'model_id' in p and job['state'] == 'success' and not job['plate_id']:
                tick_plate(c, job)
            sync_model_log(c, job, iso(time.time()))
        return jsonify(ok=True)

    @app.delete('/api/print-jobs/<id>')
    def remove_print_job(id):
        with db() as c:
            job = stored(c, id)
            if job['state'] in OPEN_STATES:
                raise ValueError('This print is still running. You can remove it when it ends.')
            if job['log_id']:
                c.execute('DELETE FROM print_logs WHERE id=?', (job['log_id'],))
            c.execute('DELETE FROM print_jobs WHERE id=?', (id,))
        (folder / (job['id'] + '.jpg')).unlink(missing_ok=True)
        return jsonify(ok=True)

    @app.get('/api/print-jobs/<id>/photo')
    def print_job_photo(id):
        with db() as c:
            job = stored(c, id)
        path = folder / (job['id'] + '.jpg')
        if not job['photo'] or not path.is_file():
            abort(404, 'No photo was saved for this print.')
        return send_file(path, mimetype='image/jpeg')

    return recorder
