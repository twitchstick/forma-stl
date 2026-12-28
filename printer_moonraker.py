"""Live, read-only status for the Snapmaker U1 over its local Moonraker web service.

The U1 runs Klipper with Snapmaker's Moonraker in front of it. Each enabled printer
gets one background thread that asks for its status every few seconds and normalises
the answer into the same status object the Bambu Lab connection produces, so the
pages, the print recorder and the project board need not know the difference.

Read-only guarantee: everything in this file goes through Moonraker.fetch(), which
sends plain HTTP GET requests for status, print details and pictures. The one other
message is WAKE_CAMERA: factory firmware only writes camera pictures after it has been
asked to, so the camera reader sends that fixed request while someone is watching.
Nothing here can start, pause, stop, move or heat anything.

Object and field names come from Snapmaker's published source (u1-klipper, u1-moonraker).
"""

import base64
import copy
import http.client
import json
import logging
import math
import os
import re
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from printer_status import ACTIVE_STATES, STALE_AFTER, as_dict, as_list, colour, integer, num, temp_pair

log = logging.getLogger('forma.printers')

PORTS = (7125, 80)  # Moonraker itself, then the web server in front of it.
POLL_SECONDS = 3
TIMEOUT = 5
MAX_REPLY = 1_000_000  # bytes; anything larger is ignored
MAX_PICTURE = 4 * 1024 * 1024
LOOKUPS = 5  # tries to find a new print's details; they can appear a moment after it starts
TOOLHEADS = ('extruder', 'extruder1', 'extruder2', 'extruder3')
HEATER = 'temperature,target,nozzle_diameter,nozzle_volume_type'
OBJECTS = {
    'webhooks': 'state,state_message',
    'print_stats': 'state,filename,print_duration,total_duration,exception,message,info',
    'virtual_sdcard': 'progress',
    'toolhead': 'extruder',
    'heater_bed': 'temperature,target',
    **{name: HEATER for name in TOOLHEADS},
    'temperature_sensor cavity': 'temperature',
    'fan': 'speed',
    'fan_generic e1_fan': 'speed',
    'fan_generic e2_fan': 'speed',
    'fan_generic e3_fan': 'speed',
    'fan_generic cavity_fan': 'speed',
    'led cavity_led': 'color_data',
    'gcode_move': 'speed_factor',
    'machine_state_manager': 'main_state,action_code',
    'print_task_config': 'filament_vendor,filament_type,filament_sub_type,filament_color_rgba,'
    'filament_exist,extruders_used,extruder_map_table',
    'exception_manager': 'exceptions',
}
STATUS_PATH = '/printer/objects/query?' + '&'.join(quote(name) + '=' + fields for name, fields in OBJECTS.items())
HISTORY_PATH = '/server/history/list?limit=1&order=desc'
# The one message that is not a plain read. A constant: nothing is ever formatted into it.
WAKE_CAMERA = (
    b'{"jsonrpc":"2.0","method":"camera.start_monitor","params":{"domain":"lan","interval":0,"req_id":1},"id":1}'
)

STATES = {'printing': 'RUNNING', 'paused': 'PAUSE', 'complete': 'FINISH', 'error': 'FAILED'}
LABELS = {
    'PREPARE': 'Preparing',
    'RUNNING': 'Printing',
    'PAUSE': 'Paused',
    'FINISH': 'Finished',
    'FAILED': 'Failed',
    'IDLE': 'Idle',
}
# How Moonraker's own history names an ending; anything else is a failure.
HISTORY_ENDS = {'completed': 'FINISH', 'cancelled': 'CANCELLED'}
# machine_state_manager: what the printer is busy with, as a whole and right now.
BUSY = {
    2: 'Calibrating toolhead offsets',
    3: 'Bed levelling',
    4: 'Flow calibration',
    5: 'Vibration calibration',
    6: 'Updating firmware',
    7: 'Needs attention',
    8: 'Bed screw adjustment',
    9: 'Loading filament',
    10: 'Unloading filament',
    11: 'Loading filament by hand',
    12: 'Calibrating toolhead docks',
    13: 'Calibrating the origin',
}
STEPS = {
    1: 'Homing',
    2: 'Checking the build plate',
    3: 'Heating the chamber',
    128: 'Restoring after a power cut',
    129: 'Paused',
    130: 'Resuming',
    131: 'Switching to a spare spool',
    132: 'Checking toolheads',
    133: 'Feeding filament',
    134: 'Priming nozzles',
    135: 'Unloading filament',
    136: 'Checking the bed is clear',
    200: 'Cleaning nozzle',
    201: 'Cooling nozzle',
    256: 'Bed levelling',
    257: 'Heating the bed',
    258: 'Scanning the bed',
    **{n: 'Checking toolhead offsets' for n in range(196, 200)},
    **{n: 'Flow calibration' for n in range(320, 324)},
    384: 'Vibration calibration',
}
MODULES = {
    522: 'Motion system',
    523: 'Toolhead',
    524: 'Camera',
    525: 'Filament feeder',
    526: 'Heated bed',
    527: 'Chamber',
    528: 'Homing',
    529: 'G-code',
    530: 'Calibration',
    531: 'Print file',
    532: 'Camera detection',
    533: 'Air purifier',
    2052: 'System',
}
SEVERITY = {1: 'info', 2: 'common', 3: 'serious'}
FILE_TYPE = re.compile(r'\.(gcode|3mf)$', re.I)
PLATE = re.compile(r'(?:^|[\W_])plate[\s_-]*0*(\d{1,3})\)?$', re.I)


# ---------- Reading ----------


class Unreachable(Exception):
    """No usable answer from the printer. The text is safe to show."""


class KeyRefused(Unreachable):
    pass


class NotFound(Unreachable):
    pass


class Stream:
    """Hands over what has arrived, instead of waiting until everything asked for is there."""

    def __init__(self, link, reply):
        self.link, self.reply = link, reply

    def read(self, size=65536):
        return self.reply.read1(size)

    def close(self):
        self.reply.close()
        self.link.close()

    def __enter__(self):
        return self

    def __exit__(self, *problem):
        self.close()


class Moonraker:
    """Bounded HTTP GET requests to one printer. Never follows a redirect to somewhere else."""

    def __init__(self, host, key='', ports=PORTS, timeout=TIMEOUT):
        self.host, self.key, self.ports, self.timeout = host, key, ports, timeout
        self.port = None  # The port that answered last.

    def headers(self):
        return {'X-Api-Key': self.key} if self.key else {}

    def ask(self, link, path):
        link.request('GET', path, headers={'Accept': '*/*', **self.headers()})
        return link.getresponse()

    def fetch(self, path, port, limit=MAX_REPLY):
        link = http.client.HTTPConnection(self.host, port, timeout=self.timeout)
        try:
            reply = self.ask(link, path)
            if reply.status in (401, 403):
                raise KeyRefused('The printer asks for an API key, or refused the one saved.')
            if reply.status == 404:
                raise NotFound('The printer does not know this address.')
            if reply.status == 503:
                raise Unreachable('The printer is on, but still starting up or stopped by an error. Check its screen.')
            if reply.status != 200:
                raise Unreachable(f'The printer answered with error {reply.status}.')
            body = reply.read(limit + 1)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise Unreachable(f'Can’t reach the printer at {self.host} ({type(exc).__name__}).') from None
        finally:
            link.close()
        if len(body) > limit:
            raise Unreachable('The printer sent more than expected.')
        return body

    def open_stream(self, path, port):
        """An endless reply as something to read from (and close), or None if there is none."""
        link = http.client.HTTPConnection(self.host, port, timeout=self.timeout)
        try:
            reply = self.ask(link, path)
            if reply.status == 200 and not (reply.getheader('Content-Type') or '').startswith('text/'):
                return Stream(link, reply)
        except (OSError, http.client.HTTPException, ValueError):
            pass
        link.close()
        return None

    def result(self, path):
        """The "result" of a Moonraker request, from whichever port has Moonraker behind it."""
        problem = None
        for port in (self.port,) if self.port else self.ports:
            try:
                body = self.fetch(path, port)
                reply = json.loads(body)
                if not isinstance(reply, dict) or not isinstance(reply.get('result'), dict):
                    raise ValueError
                self.port = port
                return reply['result']
            except (ValueError, RecursionError):
                problem = problem or NotFound('Something answers at this address, but not a Snapmaker U1.')
            except Unreachable as exc:
                # An answer says more than a closed port.
                if problem is None or isinstance(exc, KeyRefused):
                    problem = exc
        if not isinstance(problem, NotFound):
            self.port = None  # Look on both ports next time.
        raise problem

    def status(self):
        return as_dict(self.result(STATUS_PATH).get('status'))

    def details(self, filename):
        return self.result('/server/files/metadata?filename=' + quote(filename, safe=''))

    def last_job(self):
        jobs = as_list(self.result(HISTORY_PATH).get('jobs'))
        return as_dict(jobs[0]) if jobs else {}

    def picture(self, path, port):
        body = self.fetch(path, port, MAX_PICTURE)
        return body if body[:2] == b'\xff\xd8' else None

    def wake_camera(self):
        """Ask factory firmware to refresh its camera picture for a while."""
        port = self.port or self.ports[0]
        extra = ''.join(f'{name}: {value}\r\n' for name, value in self.headers().items())
        hello = (
            f'GET /websocket HTTP/1.1\r\nHost: {self.host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n{extra}\r\n'
        )
        try:
            with socket.create_connection((self.host, port), timeout=self.timeout) as link:
                link.sendall(hello.encode('ascii'))
                answer = b''
                while b'\r\n\r\n' not in answer and len(answer) < 16384:
                    piece = link.recv(4096)
                    if not piece:
                        break
                    answer += piece
                if not answer.startswith(b'HTTP/1.1 101'):
                    return False
                # One masked text frame, as WebSocket clients must send.
                mask = os.urandom(4)
                body = bytes(b ^ mask[i % 4] for i, b in enumerate(WAKE_CAMERA))
                link.sendall(bytes([0x81, 0x80 | len(WAKE_CAMERA)]) + mask + body)
                # Stay until the camera service has answered, or a moment has passed.
                deadline, heard = time.monotonic() + self.timeout, b''
                while time.monotonic() < deadline and len(heard) < 65536:
                    piece = link.recv(4096)
                    if not piece:
                        break
                    heard = heard[-200:] + piece
                    if b'"id":1' in heard.replace(b' ', b''):
                        break
            return True
        except (OSError, ValueError):
            return False

    def camera_path(self):
        """(path, port) of a ready-made snapshot, or None on factory firmware, which has none."""
        try:
            cameras = as_list(self.result('/server/webcams/list').get('webcams'))
        except KeyRefused:
            raise
        except Unreachable:
            cameras = []
        places = []
        for camera in cameras:
            camera = as_dict(camera)
            url = camera.get('snapshot_url')
            if (
                camera.get('enabled') is False
                or not isinstance(url, str)
                or 'screen' in str(camera.get('name')).lower()
            ):
                continue
            try:
                parts = urlsplit(url.strip())
                port = parts.port or 80
            except ValueError:
                continue
            # Only ever the printer itself, whatever address its settings name.
            if parts.scheme not in ('', 'http') or (parts.hostname or self.host).lower() != self.host.lower():
                continue
            path = '/' + parts.path.lstrip('/') + ('?' + parts.query if parts.query else '')
            if re.fullmatch(r'[!-~]+', path):
                places.append((path, port))
        for place in [*places, ('/webcam/snapshot.jpg', 80), ('/webcam/?action=snapshot', 80)]:
            try:
                if self.picture(*place):
                    return place
            except Unreachable:
                continue
        return None


# ---------- Status ----------


def words(value):
    """Text from the printer, or None. Snapmaker writes NONE for "not set"."""
    value = ' '.join(value.split())[:200] if isinstance(value, str) else ''
    return value if value and value.upper() != 'NONE' else None


def at(values, index):
    values = as_list(values)
    return values[index] if index < len(values) else None


def problem(raw):
    """One printer exception as {code, module, severity, text, url}, or None."""
    raw = as_dict(raw)
    module, index, code = integer(raw.get('id')), integer(raw.get('index')), integer(raw.get('code'))
    if module is None or code is None:
        return None
    level = integer(raw.get('level')) or 3
    name = MODULES.get(module, 'Printer')
    if module in (523, 525) and index is not None and 0 <= index < len(TOOLHEADS):
        name += f' {index + 1}'
    return {
        'code': f'{level:04d}-{module:04d}-{index or 0:04d}-{code:04d}',
        'module': name,
        'severity': SEVERITY.get(level, 'serious'),
        'text': f'{name}: {words(raw.get("message")) or "see the printer’s screen."}',
        'url': '',
    }


def run_state(status):
    """print_stats.state, except that a print cannot go on once the printer's software has stopped."""
    state = as_dict(status.get('print_stats')).get('state')
    state = state if isinstance(state, str) else ''
    stopped = as_dict(status.get('webhooks')).get('state') in ('shutdown', 'error')
    return 'error' if stopped and state in ('printing', 'paused') else state


def how_it_ended(status):
    """FINISH, FAILED or CANCELLED once a print is over, otherwise None."""
    state = run_state(status)
    if state == 'cancelled':
        # The printer also gives up by cancelling; then it says what was wrong.
        cause = as_dict(as_dict(status.get('print_stats')).get('exception'))
        return 'FAILED' if (integer(cause.get('level')) or 0) >= 3 else 'CANCELLED'
    return {'complete': 'FINISH', 'error': 'FAILED'}.get(state)


def running(status):
    return run_state(status) in ('printing', 'paused')


def file_of(status):
    name = as_dict(status.get('print_stats')).get('filename')
    return name if isinstance(name, str) else ''


def job_name(filename):
    name = filename.replace('\\', '/').rsplit('/', 1)[-1]
    while FILE_TYPE.search(name):
        name = FILE_TYPE.sub('', name)
    return name


def plate_number(filename):
    found = PLATE.search(job_name(filename))
    return int(found[1]) or None if found else None


def share(value):
    n = num(as_dict(value).get('speed'))
    return None if n is None else max(0, min(100, round(float(as_dict(value)['speed']) * 100)))


def exact(value):
    """Like num, without rounding: for seconds and for fractions of one."""
    return float(value) if num(value) is not None else None


def active_head(status):
    name = as_dict(status.get('toolhead')).get('extruder')
    return TOOLHEADS.index(name) if name in TOOLHEADS else None


def used_heads(status):
    """Toolheads the current print uses; the one in the carriage when the printer does not say."""
    used = as_list(as_dict(status.get('print_task_config')).get('extruders_used'))
    heads = [n for n in range(len(TOOLHEADS)) if at(used, n) is True]
    head = active_head(status)
    return heads or ([] if head is None else [head])


def grams_per_head(status, details):
    """{slot: grams} the sliced file needs from each toolhead, or None when the file does not say."""
    weights = [exact(w) for w in as_list(details.get('filament_weight'))]
    # The slicer's filament 1 may be printed by any toolhead; the printer keeps the table.
    table = as_list(as_dict(status.get('print_task_config')).get('extruder_map_table'))
    plan = {}
    for n, grams in enumerate(weights):
        if not grams or not 0 < grams <= 20_000:
            continue
        head = integer(at(table, n)) if table else n
        if head is None or not 0 <= head < len(TOOLHEADS):
            return None
        plan[f'0:{head}'] = plan.get(f'0:{head}', 0) + grams
    return plan or None


def filament(status):
    """The four spools as one unit of slots, or [] when the printer does not list them."""
    config = as_dict(status.get('print_task_config'))
    present = as_list(config.get('filament_exist'))
    head = active_head(status)
    trays = []
    for n in range(min(len(TOOLHEADS), len(present))):
        empty = present[n] is not True
        kind, sub = words(at(config.get('filament_type'), n)), words(at(config.get('filament_sub_type'), n))
        name = ' '.join(filter(None, (words(at(config.get('filament_vendor'), n)), kind, sub)))
        trays.append(
            {
                'id': n,
                'unit': 0,
                'material': None if empty else kind or 'Filament',
                'name': None if empty else name or None,
                'color': None if empty else colour(at(config.get('filament_color_rgba'), n)),
                'remaining': None,
                'empty': empty,
                'active': n == head and not empty,
                'tracked': False,  # The U1 does not measure what is left on a spool.
            }
        )
    if not trays:
        return []
    return [
        {
            'id': 0,
            'name': 'Toolheads',
            'slot': 'Toolhead',
            'humidity_level': None,
            'humidity_percent': None,
            'temperature': None,
            'trays': trays,
        }
    ]


def minutes_left(stats, progress, estimate):
    """From the slicer's estimate, or from the progress so far once the print outlasts it."""
    spent = exact(stats.get('print_duration')) or 0
    left = estimate - spent if estimate else 0
    if left <= 0 and progress and progress >= 0.02 and spent:
        left = spent / progress - spent
    return math.ceil(left / 60) if 0 < left < 6_000_000 else None


def normalise(status, details=None, now=None):
    """The status object of printer_status.normalise, from Klipper's objects. Never raises on bad data."""
    now = now if now is not None else time.time()
    status, details = as_dict(status), as_dict(details)
    stats = as_dict(status.get('print_stats'))
    ended = how_it_ended(status)
    state = STATES.get(run_state(status), 'IDLE')
    if ended == 'FAILED':
        state = 'FAILED'
    if state == 'RUNNING' and not exact(stats.get('print_duration')):
        state = 'PREPARE'  # Nothing has been extruded yet.
    active = state in ACTIVE_STATES

    progress = exact(as_dict(status.get('virtual_sdcard')).get('progress'))
    percent = max(0, min(100, int(progress * 100))) if progress is not None else None
    if state == 'FINISH':
        percent = 100
    remaining = minutes_left(stats, progress, exact(details.get('estimated_time'))) if active else None
    eta = None
    if remaining:
        finish = datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=remaining)
        eta = finish.isoformat().replace('+00:00', 'Z')

    machine = as_dict(status.get('machine_state_manager'))
    main, step = integer(machine.get('main_state')), integer(machine.get('action_code'))
    stage = STEPS.get(step) if active or main in BUSY else None
    stage = stage or BUSY.get(main) or ('Printing' if state == 'RUNNING' else None)

    cause = problem(stats.get('exception')) if state in ('PAUSE', 'FAILED') else None
    error = {'code': cause['code'], 'text': cause['text']} if cause else None
    if cause and state == 'PAUSE':
        stage = 'Paused: ' + cause['text']
    hooks = as_dict(status.get('webhooks'))
    if not error and hooks.get('state') in ('shutdown', 'error'):
        first = next(iter(str(hooks.get('state_message') or '').strip().splitlines()), '')
        error = {'code': 'stopped', 'text': words(first) or 'The printer has stopped. Check its screen.'}
    if not error and state == 'FAILED':
        error = {'code': 'failed', 'text': words(stats.get('message')) or 'The print stopped with an error.'}
    problems = {
        p['code']: p for p in map(problem, as_list(as_dict(status.get('exception_manager')).get('exceptions'))) if p
    }
    if error:
        problems.pop(error['code'], None)

    heads = [(n, as_dict(status.get(name))) for n, name in enumerate(TOOLHEADS) if as_dict(status.get(name))]
    head = active_head(status)
    fan = 'fan' if not head else f'fan_generic e{head}_fan'
    factor = exact(as_dict(status.get('gcode_move')).get('speed_factor'))
    lights = []
    colours = as_list(as_dict(status.get('led cavity_led')).get('color_data'))
    if colours:
        on = any((num(part) or 0) > 0 for led in colours for part in as_list(led))
        lights = [{'name': 'Chamber light', 'mode': 'on' if on else 'off', 'on': on}]
    info = as_dict(stats.get('info'))
    bed = as_dict(status.get('heater_bed'))
    file = file_of(status)
    units = filament(status)
    return {
        'state': state,
        'state_label': 'Cancelled' if ended == 'CANCELLED' else LABELS[state],
        'stage': stage,
        'stage_id': step,
        'job': {
            'name': job_name(file) or None,
            'file': file or None,
            'percent': percent,
            'remaining_minutes': remaining,
            'eta': eta,
            'layer': integer(info.get('current_layer')),
            'total_layers': integer(info.get('total_layer')) or integer(details.get('layer_count')),
        },
        'temperatures': {
            'nozzles': [
                {'index': n, **temp_pair(num(h.get('temperature')), num(h.get('target'))), 'label': f'Toolhead {n + 1}'}
                for n, h in heads
            ],
            'bed': temp_pair(num(bed.get('temperature')), num(bed.get('target'))),
            'chamber': temp_pair(num(as_dict(status.get('temperature_sensor cavity')).get('temperature')), None),
        },
        'active_nozzle': head,
        'fans': {
            'part_cooling': share(status.get(fan)),
            'aux': None,
            'chamber': share(status.get('fan_generic cavity_fan')),
            'heatbreak': None,
        },
        'speed': {'level': None, 'name': None, 'percent': round(factor * 100) if factor else None},
        'wifi_dbm': None,
        'lights': lights,
        'nozzles': [
            {
                'index': n,
                'label': f'Nozzle {n + 1}',
                'diameter': num(h.get('nozzle_diameter')),
                'type': words(str(h.get('nozzle_volume_type') or '').replace('_', ' ').capitalize()),
            }
            for n, h in heads
        ],
        'ams': {
            'units': units,
            'external': None,
            'active_tray': next(({'unit': 0, 'tray': t['id']} for u in units for t in u['trays'] if t['active']), None),
        },
        'errors': {'print_error': error, 'hms': list(problems.values())},
        'camera': 'moonraker',
    }


# ---------- Connection ----------


class MoonrakerConnection:
    """One U1's live link, in its own daemon thread. Same outside as printer_status.BambuConnection."""

    def __init__(self, printer, client_factory=None, clock=time.time):
        self.id = printer['id']
        self.host = printer['host']
        self._code = printer.get('access_code') or ''
        self.client = (client_factory or Moonraker)(self.host, self._code)
        self.clock = clock
        self.status = {}
        self.state = 'connecting'
        self.error = ''
        self.last_message = None
        # About the current print, or the last one once it has ended.
        self.details = {}  # what the slicer wrote in the file
        self.task = ''  # the printer's own number for this print
        self.started = None
        self.lookups = 0  # tries left to find the two above
        self.last_print_error = (None, None)  # (code, when)
        self.last_end = (None, None)  # ('FINISH', 'FAILED' or 'CANCELLED', when)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None

    @staticmethod
    def row_key(row):
        return ('moonraker', row['host'], row.get('access_code') or '')

    def key(self):
        return ('moonraker', self.host, self._code)

    def start(self):
        self.thread = threading.Thread(target=self.run, name='forma-printer-' + self.id[:8], daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()

    def take(self, status, quiet_end=None):
        """Remember one status and what changed in it."""
        with self.lock:
            now, old = self.clock(), self.status
            stats, before = as_dict(status.get('print_stats')), as_dict(old.get('print_stats'))
            total = exact(stats.get('total_duration')) or 0
            if running(status):
                # A second run of the same file starts its clock again.
                again = total < (exact(before.get('total_duration')) or 0) - 5
                if not running(old) or file_of(status) != file_of(old) or again:
                    self.details, self.task, self.lookups = {}, '', LOOKUPS
                    self.started = now - total
            ended = how_it_ended(status)
            if ended and ended != how_it_ended(old):
                self.last_end = (ended, now)
            elif quiet_end:
                self.last_end = (quiet_end, now)
            if run_state(status) in ('error', 'paused') or ended == 'FAILED':
                cause = problem(stats.get('exception'))
                if cause:
                    self.last_print_error = (cause['code'], now)
            self.status, self.last_message = status, now
            self.state, self.error = 'online', ''

    def quiet_end(self, status):
        """How the print ended when the printer was back to idle before Forma looked again."""
        with self.lock:
            old, task = self.status, self.task
        if not running(old) or running(status) or how_it_ended(status):
            return None
        try:
            job = self.client.last_job()
        except KeyRefused:
            raise
        except Unreachable:
            return None
        same = str(job.get('job_id') or '') == task if task else job.get('filename') == file_of(old)
        result = job.get('status')
        if not same or not isinstance(result, str) or result == 'in_progress':
            return None
        return HISTORY_ENDS.get(result, 'FAILED')

    def look_up(self):
        """The slicer's details and the printer's number for a print that just started."""
        with self.lock:
            file, needed = file_of(self.status), self.lookups > 0 and running(self.status)
            self.lookups -= 1 if needed else 0
            details, task = self.details, self.task
        if not needed or not file:
            return
        try:
            details = details or self.client.details(file)
        except Unreachable:
            pass
        try:
            job = {} if task else self.client.last_job()
            if job.get('status') == 'in_progress' and job.get('filename') == file:
                task = str(job.get('job_id') or '')[:100]
        except Unreachable:
            pass
        with self.lock:
            if file_of(self.status) == file:
                self.details, self.task = as_dict(details), task
                if details and task:
                    self.lookups = 0

    def poll(self):
        status = self.client.status()
        if not as_dict(status.get('print_stats')).get('state'):
            raise Unreachable('This printer does not report print status. Is it a Snapmaker U1?')
        self.take(status, self.quiet_end(status))
        self.look_up()

    def run(self):
        delay = POLL_SECONDS
        while not self.stopping.is_set():
            try:
                self.poll()
                delay = POLL_SECONDS
            except Unreachable as exc:
                refused = isinstance(exc, KeyRefused)
                with self.lock:
                    self.state = 'auth_failed' if refused else 'offline'
                    self.error = str(exc)
                delay = 300 if refused else min(max(delay, 2) * 2, 60)
            except Exception as exc:
                log.warning('Printer %s: status could not be read (%s)', self.id, type(exc).__name__)
                with self.lock:
                    self.state, self.error = 'offline', 'The printer’s status could not be read.'
                delay = 60
            self.stopping.wait(delay)

    def snapshot(self):
        with self.lock:
            status, details = copy.deepcopy(self.status), self.details
            state, error, last = self.state, self.error, self.last_message
        now = self.clock()
        return {
            'state': state,
            'error': error,
            'updated_at': datetime.fromtimestamp(last, timezone.utc).isoformat().replace('+00:00', 'Z')
            if last
            else None,
            'stale': bool(state == 'online' and last and now - last > STALE_AFTER),
        }, normalise(status, details, now) if status else None

    def job_facts(self):
        """What the print recorder needs beyond the public status, or None while nothing current is known."""
        with self.lock:
            if self.state != 'online' or not self.status or self.clock() - self.last_message > STALE_AFTER:
                return None
            return {
                'task': self.task,
                'started': self.started,
                'plate': plate_number(file_of(self.status)),
                'feeding': {(0, head) for head in used_heads(self.status)},
                'tags': {},
                'plan': grams_per_head(self.status, self.details),
                'print_error': self.last_print_error,
                'end': self.last_end,
            }


class FakeMoonraker(MoonrakerConnection):
    """Development preview: a sample status instead of a connection (FORMA_FAKE_PRINTERS=1)."""

    def run(self):
        from printer_fixtures import U1_DETAILS, U1_STATUS

        self.take(copy.deepcopy(U1_STATUS))
        with self.lock:
            self.details = U1_DETAILS
        while not self.stopping.wait(2):
            with self.lock:
                self.last_message = self.clock()


def test_connection(host, key='', client=None):
    """Short read-only check. Returns {result, message}."""
    client = client or Moonraker(host, key)
    try:
        status = client.status()
    except KeyRefused as exc:
        return {'result': 'auth_failed', 'message': str(exc)}
    except Unreachable as exc:
        return {
            'result': 'unreachable',
            'message': str(exc)
            + ' Check the IP address, that the printer is on, and that its network settings allow LAN access.',
        }
    if not as_dict(status.get('print_stats')).get('state'):
        return {'result': 'no_data', 'message': 'Connected, but the printer sent no print status.'}
    return {'result': 'online', 'message': 'Connected. The printer is sending its status.'}
