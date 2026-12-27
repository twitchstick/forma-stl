"""Live, read-only status for Bambu Lab printers over their local MQTT broker.

Each enabled printer gets one background thread holding a TLS connection to
host:8883 (user "bblp", password = access code), subscribed to
device/<serial>/report. Reports are merged into one state per printer and
normalised into a small, stable status object for the browser.

Read-only guarantee: the only message Forma ever publishes is the "pushall"
status request below, from the single helper send_pushall(), at most once
every five minutes per printer (P1-series printers lag when asked more often).
There is no code path that sends print, pause, stop, light, fan, speed or any
other command.
"""

import copy
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger('forma.printers')

PORT = 8883
USERNAME = 'bblp'
PUSHALL_INTERVAL = 300  # seconds between status requests, per printer
STALE_AFTER = 60  # seconds without a report before status counts as stale
MAX_REPORT = 1_000_000  # bytes; anything larger is ignored
# The one message Forma may send to a printer. A constant: nothing is ever formatted into it.
PUSHALL_PAYLOAD = b'{"pushing":{"sequence_id":"0","command":"pushall"}}'
# P1 and A1 printers on authorization firmware in cloud mode may show HMS
# 0500_0500_0001_0007 ("MQTT command verification failed") after a pushall.
# The owner chose full status anyway: an idle P1S sends almost nothing on its own.
REJECTED_COMMAND_HMS = '0500_0500_0001_0007'
# Printers without a chamber temperature sensor (they report a placeholder value).
NO_CHAMBER_PREFIXES = ('p1', 'a1')


HMS_KNOWN_TEXT = {
    REJECTED_COMMAND_HMS: 'The printer could not verify a command (cloud mode). On P1-series printers '
    'Forma\u2019s read-only status request can cause this; it is harmless. Dismiss it on the printer screen.',
}


STATE_LABELS = {
    'IDLE': 'Idle',
    'PREPARE': 'Preparing',
    'RUNNING': 'Printing',
    'PAUSE': 'Paused',
    'FINISH': 'Finished',
    'FAILED': 'Failed',
    'SLICING': 'Slicing',
}
ACTIVE_STATES = ('PREPARE', 'RUNNING', 'PAUSE', 'SLICING')
# stg_cur values as reported by Bambu Lab firmware (community-documented).
STAGES = {
    0: 'Printing',
    1: 'Auto bed levelling',
    2: 'Heatbed preheating',
    3: 'Vibration compensation',
    4: 'Changing filament',
    5: 'M400 pause',
    6: 'Paused: filament ran out',
    7: 'Heating nozzle',
    8: 'Calibrating extrusion',
    9: 'Scanning bed surface',
    10: 'Inspecting first layer',
    11: 'Identifying build plate',
    12: 'Calibrating Micro Lidar',
    13: 'Homing toolhead',
    14: 'Cleaning nozzle tip',
    15: 'Checking extruder temperature',
    16: 'Paused by user',
    17: 'Paused: front cover fell',
    18: 'Calibrating Micro Lidar',
    19: 'Calibrating extrusion flow',
    20: 'Paused: nozzle temperature fault',
    21: 'Paused: heatbed temperature fault',
    22: 'Unloading filament',
    23: 'Paused: skipped step',
    24: 'Loading filament',
    25: 'Calibrating motor noise',
    26: 'Paused: AMS lost',
    27: 'Paused: heatbreak fan too slow',
    28: 'Paused: chamber temperature fault',
    29: 'Cooling chamber',
    30: 'Paused by G-code',
    31: 'Motor noise showoff',
    32: 'Paused: nozzle covered with filament',
    33: 'Paused: cutter error',
    34: 'Paused: first layer error',
    35: 'Paused: nozzle clog',
    36: 'Checking accuracy before calibration',
    37: 'Absolute accuracy calibration',
    38: 'Checking accuracy after calibration',
    39: 'Calibrating nozzle offset',
    40: 'High-temperature bed levelling',
    41: 'Checking quick release',
    42: 'Checking door and cover',
    43: 'Laser calibration',
    44: 'Checking platform',
    45: 'Checking bird’s-eye camera position',
    46: 'Calibrating bird’s-eye camera',
    47: 'Bed levelling, phase 1',
    48: 'Bed levelling, phase 2',
    49: 'Heating chamber',
    50: 'Cooling heatbed',
    51: 'Printing calibration lines',
}
SPEEDS = {1: 'silent', 2: 'standard', 3: 'sport', 4: 'ludicrous'}
HMS_MODULES = {
    0x03: 'Motion controller',
    0x05: 'Mainboard',
    0x07: 'AMS',
    0x08: 'Toolhead',
    0x0C: 'Camera and AI monitoring',
    0x12: 'AMS Lite',
    0x18: 'AMS HT',
}
HMS_SEVERITY = {1: 'fatal', 2: 'serious', 3: 'common', 4: 'info'}
HMS_URL = 'https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/'
# Models with an RTSPS camera on port 322; the others stream JPEG on port 6000.
RTSP_PRESETS = ('h2d', 'h2s', 'x1', 'x1c', 'x1e')
NOZZLE_TYPES = {
    'stainless_steel': 'Stainless steel',
    'hardened_steel': 'Hardened steel',
    'HS01': 'Hardened steel',
    'HH01': 'Hardened steel, high flow',
    'HS00': 'Stainless steel',
}


# ---------- The single publish ----------


class PushallGate:
    """Remembers when each printer was last asked for a full status, across reconnects."""

    def __init__(self, interval=PUSHALL_INTERVAL, clock=time.monotonic):
        self.interval, self.clock = interval, clock
        self.sent = {}
        self.lock = threading.Lock()

    def allow(self, serial):
        with self.lock:
            now = self.clock()
            last = self.sent.get(serial)
            if last is not None and now - last < self.interval:
                return False
            self.sent[serial] = now
            return True


PUSHALL_GATE = PushallGate()


def send_pushall(client, serial, gate=None):
    """Ask a printer for one full status report. The only publish in Forma.

    Returns True when sent, False when the printer was asked less than five
    minutes ago. The topic is built from the validated serial; the payload is
    the constant PUSHALL_PAYLOAD.
    """
    if not (gate or PUSHALL_GATE).allow(serial):
        return False
    client.publish('device/' + serial + '/request', PUSHALL_PAYLOAD, qos=0)
    return True


# ---------- Merging reports ----------


def _keyed(items):
    return bool(items) and all(isinstance(i, dict) and 'id' in i for i in items)


def merge(target, delta, path=()):
    """Merge an incremental report into the stored state, in place.

    Dicts merge recursively. Lists of {id: …} entries merge by id (extruders,
    nozzles), except inside "ams", where each report carries whole units and
    trays (an emptied slot arrives as just its id, so old values must go).
    Any other value replaces the stored one.
    """
    for key, value in delta.items():
        old = target.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            merge(old, value, path + (key,))
        elif isinstance(value, list) and isinstance(old, list) and 'ams' not in path + (key,):
            if _keyed(value) and _keyed(old):
                by_id = {str(i['id']): i for i in old}
                order = [str(i['id']) for i in old]
                for item in value:
                    k = str(item['id'])
                    if k in by_id:
                        merge(by_id[k], item, path + (key,))
                    else:
                        by_id[k] = copy.deepcopy(item)
                        order.append(k)
                target[key] = [by_id[k] for k in order]
            else:
                target[key] = copy.deepcopy(value)
        else:
            target[key] = copy.deepcopy(value)
    return target


# ---------- Normalising ----------


def num(value):
    """A finite number from an int, float or numeric string; otherwise None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n or n in (float('inf'), float('-inf')):
        return None
    return int(n) if n.is_integer() else round(n, 1)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    return value if isinstance(value, list) else []


def integer(value):
    n = num(value)
    return int(n) if n is not None else None


def unpack_temp(value):
    """(current, target) from a packed temperature: current in the low 16 bits, target in the high 16."""
    if isinstance(value, dict):
        return num(value.get('cur', value.get('current'))), num(value.get('tar', value.get('target')))
    n = num(value)
    if n is None:
        return None, None
    if isinstance(n, int) and n >= 0:
        return n & 0xFFFF, (n >> 16) & 0xFFFF
    return n, None


def temp_pair(current, target):
    return {'current': current, 'target': target}


def fan_percent(value):
    n = num(value)
    if n is None:
        return None
    # Bambu reports fans on a 0–15 scale.
    return max(0, min(100, round(n / 15 * 100))) if n <= 15 else max(0, min(100, round(n)))


def colour(value):
    if not isinstance(value, str) or len(value) < 6:
        return None
    hex_part = value[:6]
    try:
        int(hex_part, 16)
    except ValueError:
        return None
    if len(value) >= 8 and value[6:8] == '00' and hex_part == '000000':
        return None
    return '#' + hex_part.upper()


def hms_code(attr, code):
    return f'{attr >> 16 & 0xFFFF:04X}_{attr & 0xFFFF:04X}_{code >> 16 & 0xFFFF:04X}_{code & 0xFFFF:04X}'


def hms_entries(items):
    result = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        attr, code = integer(item.get('attr')), integer(item.get('code'))
        if attr is None or code is None or attr < 0 or code < 0:
            continue
        formatted = hms_code(attr, code)
        module = HMS_MODULES.get(attr >> 24 & 0xFF, 'Printer')
        severity = HMS_SEVERITY.get(code >> 16 & 0xFFFF, 'notice')
        result.append(
            {
                'code': formatted,
                'module': module,
                'severity': severity,
                'text': HMS_KNOWN_TEXT.get(
                    formatted, f'{module}: {severity} message. Look up this code for what it means and how to fix it.'
                ),
                'url': HMS_URL + formatted,
            }
        )
    return result


def print_error(value):
    code = integer(value)
    if not code or code < 0:
        return None
    formatted = f'{code >> 16 & 0xFFFF:04X}_{code & 0xFFFF:04X}'
    return {'code': formatted, 'text': 'The printer reported print error ' + formatted + '.'}


def tray(raw, unit_id, active):
    if not isinstance(raw, dict):
        return None
    tray_id = integer(raw.get('id'))
    material = raw.get('tray_type') if isinstance(raw.get('tray_type'), str) else ''
    remaining = integer(raw.get('remain'))
    empty = not material
    return {
        'id': tray_id,
        'unit': unit_id,
        'material': material or None,
        'name': (raw.get('tray_sub_brands') or None) if isinstance(raw.get('tray_sub_brands'), str) else None,
        'color': None if empty else colour(raw.get('tray_color')),
        'remaining': remaining if not empty and remaining is not None and 0 <= remaining <= 100 else None,
        'empty': empty,
        'active': (unit_id, tray_id) in active,
    }


def active_trays(p, device):
    """(unit, tray) pairs in use: the classic tray_now, plus each H2D extruder's slot."""
    active = set()
    ams = p.get('ams') if isinstance(p.get('ams'), dict) else {}
    now = integer(ams.get('tray_now'))
    if now is not None:
        if now == 254:
            active.add(('external', 254))
        elif 0 <= now < 254:
            active.add((now // 4, now % 4) if now < 128 else (now, 0))
    for ext in as_list(as_dict(device.get('extruder')).get('info')):
        snow = integer(ext.get('snow')) if isinstance(ext, dict) else None
        if snow is None or snow == 0xFFFF:
            continue
        unit, slot = snow >> 8 & 0xFF, snow & 0xFF
        if unit in (254, 255):
            active.add(('external', 254))
        else:
            active.add((unit, slot))
    return active


def printing_plate(p):
    """The number of the plate being printed, from its G-code file name or the printer's own count."""
    found = re.search(r'plate_(\d{1,3})\.gcode', p['gcode_file']) if isinstance(p.get('gcode_file'), str) else None
    number = int(found[1]) if found else integer(p.get('plate_idx'))
    return number if number and 1 <= number <= 999 else None


def spool_tags(p):
    """{(unit, tray): (tag, grams on a full spool)} for spools with a Bambu Lab tag."""
    tags = {}
    trays = [
        (integer(unit.get('id')), t)
        for unit in as_list(as_dict(p.get('ams')).get('ams'))
        if isinstance(unit, dict)
        for t in as_list(unit.get('tray'))
    ]
    for unit_id, t in [*trays, ('external', {**as_dict(p.get('vt_tray')), 'id': 254})]:
        # Both sides of a spool have a tag of their own, but share this number.
        tag = t.get('tray_uuid') if isinstance(t, dict) else None
        if isinstance(tag, str) and re.fullmatch(r'[0-9A-Fa-f]{16,64}', tag) and tag.strip('0'):
            grams = integer(t.get('tray_weight'))
            tags[(unit_id, integer(t.get('id')))] = (tag.upper(), grams if grams and 0 < grams <= 20_000 else None)
    return tags


def feeding_trays(p, device):
    """Like active_trays, but on a dual-nozzle printer only the nozzle in use counts."""
    extruder = as_dict(device.get('extruder'))
    info = [e for e in as_list(extruder.get('info')) if isinstance(e, dict)]
    state = integer(extruder.get('state'))
    if len(info) > 1 and state is not None:
        used = [e for e in info if integer(e.get('id')) == (state >> 4 & 0xF)]
        if used:
            return active_trays({}, {'extruder': {'info': used}})
    return active_trays(p, device)


def normalise(report, now=None, preset=''):
    """Clean status from a merged report. Unknown or missing fields become None; never raises on bad data."""
    now = now if now is not None else time.time()
    p = report.get('print') if isinstance(report, dict) and isinstance(report.get('print'), dict) else {}
    device = p.get('device') if isinstance(p.get('device'), dict) else {}
    if isinstance(report, dict) and isinstance(report.get('device'), dict) and not device:
        device = report['device']

    state = p.get('gcode_state') if isinstance(p.get('gcode_state'), str) and p.get('gcode_state') else None
    stage_id = integer(p.get('stg_cur'))
    stage = STAGES.get(stage_id) if stage_id is not None else None
    if stage_id is not None and stage is None and stage_id not in (-1, 255):
        stage = 'Stage ' + str(stage_id)
    if state not in ACTIVE_STATES and stage_id in (-1, 255, None):
        stage = None
    remaining = integer(p.get('mc_remaining_time'))
    if remaining is not None and not 0 <= remaining <= 100_000:
        remaining = None
    eta = None
    if remaining is not None and remaining > 0 and state in ACTIVE_STATES:
        eta = (
            (datetime.fromtimestamp(now, timezone.utc) + timedelta(minutes=remaining))
            .isoformat()
            .replace('+00:00', 'Z')
        )
    percent = integer(p.get('mc_percent'))

    # Temperatures: the newer "device" block wins where it has a value.
    nozzles = []
    extruder = device.get('extruder') if isinstance(device.get('extruder'), dict) else {}
    info = extruder.get('info') if isinstance(extruder.get('info'), list) else []
    for n, ext in enumerate(e for e in info if isinstance(e, dict)):
        index = integer(ext.get('id'))
        index = n if index is None else index
        cur, tar = unpack_temp(ext.get('temp'))
        nozzles.append({'index': index, **temp_pair(cur, tar)})
    nozzles.sort(key=lambda x: x['index'])
    if not nozzles and (p.get('nozzle_temper') is not None or p.get('nozzle_target_temper') is not None):
        nozzles = [{'index': 0, **temp_pair(num(p.get('nozzle_temper')), num(p.get('nozzle_target_temper')))}]
    dual = len(nozzles) > 1
    for nozzle in nozzles:
        # On the H2D, extruder 0 is the right nozzle and 1 the left.
        nozzle['label'] = ('Right nozzle' if nozzle['index'] == 0 else 'Left nozzle') if dual else 'Nozzle'
    active_nozzle = None
    ext_state = integer(extruder.get('state'))
    if dual and ext_state is not None:
        candidate = ext_state >> 4 & 0xF
        active_nozzle = candidate if any(n['index'] == candidate for n in nozzles) else None

    def device_temp(key):
        block = device.get(key) if isinstance(device.get(key), dict) else {}
        inner = block.get('info') if isinstance(block.get('info'), dict) else block
        return unpack_temp(inner.get('temp')) if 'temp' in inner else (None, None)

    bed_cur, bed_tar = device_temp('bed')
    if bed_cur is None:
        bed_cur, bed_tar = num(p.get('bed_temper')), num(p.get('bed_target_temper'))
    ch_cur, ch_tar = device_temp('ctc')
    if ch_cur is None:
        ch_cur, ch_tar = num(p.get('chamber_temper')), None
    if (preset or '').lower().startswith(NO_CHAMBER_PREFIXES):
        ch_cur, ch_tar = None, None

    nozzle_info = []
    dev_nozzles = as_list(as_dict(device.get('nozzle')).get('info'))
    for n, item in enumerate(i for i in dev_nozzles if isinstance(i, dict)):
        kind = item.get('type') if isinstance(item.get('type'), str) else None
        nozzle_info.append(
            {
                'index': integer(item.get('id')) if integer(item.get('id')) is not None else n,
                'diameter': num(item.get('diameter')),
                'type': NOZZLE_TYPES.get(kind, kind) if kind else None,
            }
        )
    if not nozzle_info and (p.get('nozzle_diameter') is not None or p.get('nozzle_type')):
        kind = p.get('nozzle_type') if isinstance(p.get('nozzle_type'), str) else None
        nozzle_info = [
            {
                'index': 0,
                'diameter': num(p.get('nozzle_diameter')),
                'type': NOZZLE_TYPES.get(kind, kind) if kind else None,
            }
        ]

    speed_level = integer(p.get('spd_lvl'))
    wifi = p.get('wifi_signal') if isinstance(p.get('wifi_signal'), str) else None
    wifi_dbm = integer(wifi.lower().replace('dbm', '')) if wifi else None
    lights = []
    for item in p.get('lights_report') if isinstance(p.get('lights_report'), list) else []:
        if isinstance(item, dict) and isinstance(item.get('node'), str):
            mode = item.get('mode') if isinstance(item.get('mode'), str) else None
            lights.append(
                {'name': item['node'].replace('_', ' ').capitalize(), 'mode': mode, 'on': mode in ('on', 'flashing')}
            )

    active = active_trays(p, device)
    ams = p.get('ams') if isinstance(p.get('ams'), dict) else {}
    units = []
    for unit in ams.get('ams') if isinstance(ams.get('ams'), list) else []:
        if not isinstance(unit, dict):
            continue
        unit_id = integer(unit.get('id'))
        humidity_raw = integer(unit.get('humidity_raw'))
        trays = [t for t in (tray(t, unit_id, active) for t in as_list(unit.get('tray')) if isinstance(t, dict)) if t]
        units.append(
            {
                'id': unit_id,
                'name': ('AMS HT ' + str(unit_id - 127) if unit_id >= 128 else 'AMS ' + chr(65 + unit_id))
                if isinstance(unit_id, int) and 0 <= unit_id < 160
                else 'AMS',
                'humidity_level': integer(unit.get('humidity')),
                'humidity_percent': humidity_raw if humidity_raw is not None and 0 <= humidity_raw <= 100 else None,
                'temperature': num(unit.get('temp')),
                'trays': trays,
            }
        )
    external = None
    if isinstance(p.get('vt_tray'), dict):
        external = tray({**p['vt_tray'], 'id': 254}, 'external', active)
    active_tray = next(
        ({'unit': t['unit'], 'tray': t['id']} for u in units for t in u['trays'] if t['active']),
        {'unit': 'external', 'tray': 254} if external and external['active'] else None,
    )

    camera = 'rtsp' if (preset or '').lower() in RTSP_PRESETS else 'jpeg'
    ipcam = p.get('ipcam') if isinstance(p.get('ipcam'), dict) else {}
    if isinstance(ipcam.get('rtsp_url'), str) and ipcam['rtsp_url'].startswith('rtsps://'):
        camera = 'rtsp'

    return {
        'state': state,
        'state_label': STATE_LABELS.get(state, state.title() if state else None),
        'stage': stage,
        'stage_id': stage_id,
        'job': {
            'name': (p.get('subtask_name') or None) if isinstance(p.get('subtask_name'), str) else None,
            'file': (p.get('gcode_file') or None) if isinstance(p.get('gcode_file'), str) else None,
            'percent': percent if percent is not None and 0 <= percent <= 100 else None,
            'remaining_minutes': remaining if remaining is not None and remaining >= 0 else None,
            'eta': eta,
            'layer': integer(p.get('layer_num')),
            'total_layers': integer(p.get('total_layer_num')),
        },
        'temperatures': {
            'nozzles': nozzles,
            'bed': temp_pair(bed_cur, bed_tar),
            'chamber': temp_pair(ch_cur, ch_tar),
        },
        'active_nozzle': active_nozzle,
        'fans': {
            'part_cooling': fan_percent(p.get('cooling_fan_speed')),
            'aux': fan_percent(p.get('big_fan1_speed')),
            'chamber': fan_percent(p.get('big_fan2_speed')),
            'heatbreak': fan_percent(p.get('heatbreak_fan_speed')),
        },
        'speed': {'level': speed_level, 'name': SPEEDS.get(speed_level), 'percent': integer(p.get('spd_mag'))},
        'wifi_dbm': wifi_dbm,
        'lights': lights,
        'nozzles': nozzle_info,
        'ams': {'units': units, 'external': external, 'active_tray': active_tray},
        'errors': {'print_error': print_error(p.get('print_error')), 'hms': hms_entries(p.get('hms'))},
        'camera': camera,
    }


# ---------- Connections ----------


def default_client_factory():
    import paho.mqtt.client as mqtt

    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311, reconnect_on_failure=False)


def tls_context():
    # The printer's certificate is self-signed: encryption is required, verification is not possible.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def is_auth_failure(reason_code):
    value = getattr(reason_code, 'value', reason_code)
    # MQTT 3.1.1 return codes 4/5 and their MQTT 5 equivalents 134/135.
    return value in (4, 5, 134, 135)


class BambuConnection:
    """One printer's live link, in its own daemon thread."""

    def __init__(self, printer, client_factory=None, clock=time.time, gate=None):
        self.id = printer['id']
        self.host = printer['host']
        self.serial = printer['serial']
        self._code = printer['access_code']
        self.preset = printer.get('preset', '')
        self.port = printer.get('port', PORT)  # Only tests use another port.
        self.client_factory = client_factory or default_client_factory
        self.clock = clock
        self.gate = gate
        self.report = {}
        self.state = 'connecting'
        self.error = ''
        self.last_message = None
        self.connected_at = None
        self.needs_report = False  # Connected, but the status request had to wait its turn.
        # Kept from the message stream: a cancelled print shows its code for only a couple
        # of seconds, too short for anything that looks at the merged state now and then.
        self.last_print_error = (None, None)  # (code, when)
        self.last_end = (None, None)  # ('FINISH' or 'FAILED', when)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None
        self.client = None

    @staticmethod
    def row_key(row):
        return (row['host'], row['serial'], row['access_code'], row.get('preset', ''))

    def key(self):
        return (self.host, self.serial, self._code, self.preset)

    def start(self):
        self.thread = threading.Thread(target=self.run, name='forma-printer-' + self.id[:8], daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        client = self.client
        if client:
            try:
                client.disconnect()
            except Exception:
                pass

    # --- MQTT callbacks ---

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, 'is_failure', False) or (isinstance(reason_code, int) and reason_code != 0):
            with self.lock:
                self.state = 'auth_failed' if is_auth_failure(reason_code) else 'offline'
                self.error = (
                    'The printer refused the access code. Check it on the printer: Settings → Network → Access Code.'
                    if self.state == 'auth_failed'
                    else 'The printer refused the connection.'
                )
            return
        with self.lock:
            self.state = 'online'
            self.error = ''
            self.connected_at = self.clock()
        client.subscribe('device/' + self.serial + '/report', qos=0)
        self.needs_report = not send_pushall(client, self.serial, self.gate)

    def on_message(self, client, userdata, message):
        self.handle_payload(message.payload)

    def handle_payload(self, payload):
        if not payload or len(payload) > MAX_REPORT:
            return
        try:
            data = json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(data, dict):
            return
        with self.lock:
            if isinstance(data.get('print'), dict):
                self.note_events(data['print'])
                merge(self.report.setdefault('print', {}), data['print'])
            if isinstance(data.get('device'), dict):
                merge(self.report.setdefault('device', {}), data['device'])
            self.last_message = self.clock()
            if self.state != 'auth_failed':
                self.state = 'online'

    def note_events(self, new):
        """Remember short-lived job events from one report. Called with the lock held, before merging."""
        error = print_error(new.get('print_error'))
        if error:
            self.last_print_error = (error['code'], self.clock())
        state = new.get('gcode_state')
        if state in ('FINISH', 'FAILED') and self.report.get('print', {}).get('gcode_state') != state:
            self.last_end = (state, self.clock())

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        with self.lock:
            if self.state == 'online':
                self.state = 'offline'
                self.error = 'Lost the connection to the printer.'

    # --- Thread ---

    def configure(self, client):
        client.username_pw_set(USERNAME, self._code)
        client.tls_set_context(tls_context())
        client.on_connect = self.on_connect
        client.on_message = self.on_message
        client.on_disconnect = self.on_disconnect

    def run(self):
        delay = 2
        while not self.stopping.is_set():
            with self.lock:
                if self.state != 'auth_failed':
                    self.state = 'connecting'
                attempt = self.connected_at
            try:
                client = self.client_factory()
                self.client = client
                self.configure(client)
                client.connect(self.host, self.port, keepalive=30)
            except (OSError, ssl.SSLError, socket.timeout, ValueError) as exc:
                with self.lock:
                    self.state = 'offline'
                    self.error = 'Can’t reach the printer at ' + self.host + ' (' + type(exc).__name__ + ').'
                self.stopping.wait(delay)
                delay = min(delay * 2, 120)
                continue
            except Exception:
                log.warning('Printer %s: connection failed unexpectedly', self.id, exc_info=False)
                self.stopping.wait(delay)
                delay = min(delay * 2, 120)
                continue
            while not self.stopping.is_set():
                rc = client.loop(timeout=1.0)
                if rc != 0:
                    break
                with self.lock:
                    online, last = self.state == 'online', self.last_message or self.connected_at or 0
                if online and (self.needs_report or self.clock() - last > STALE_AFTER):
                    # A quiet printer, or a reconnect that came too soon after the last request:
                    # one more full report, still at most every five minutes.
                    if send_pushall(client, self.serial, self.gate):
                        self.needs_report = False
            try:
                client.disconnect()
            except Exception:
                pass
            with self.lock:
                failed = self.state == 'auth_failed'
                if self.state == 'online' or self.state == 'connecting':
                    self.state = 'offline'
                    self.error = self.error or 'Lost the connection to the printer.'
            if self.connected_at != attempt:
                delay = 2  # It was connected; start the backoff again.
            if failed:
                # Don't hammer a printer with a wrong code; the owner fixes it in Settings.
                self.stopping.wait(300)
            else:
                self.stopping.wait(delay)
                delay = min(delay * 2, 120)

    def snapshot(self):
        with self.lock:
            report = copy.deepcopy(self.report)
            state, error, last = self.state, self.error, self.last_message
            heard = last or self.connected_at
        now = self.clock()
        status = normalise(report, now, self.preset) if report else None
        return {
            'state': state,
            'error': error,
            'updated_at': datetime.fromtimestamp(last, timezone.utc).isoformat().replace('+00:00', 'Z')
            if last
            else None,
            'stale': bool(state == 'online' and heard and now - heard > STALE_AFTER),
        }, status

    def job_facts(self):
        """What the print recorder needs beyond the public status, or None until a report has arrived."""
        with self.lock:
            if self.state != 'online' or not self.last_message or not self.report:
                return None
            if self.last_message < (self.connected_at or 0) or self.clock() - self.last_message > STALE_AFTER:
                return None
            p = as_dict(self.report.get('print'))
            device = as_dict(p.get('device')) or as_dict(self.report.get('device'))
            return {
                'task': next(
                    (str(p[k]) for k in ('task_id', 'subtask_id') if str(p.get(k) or '0') not in ('0', '-1')), ''
                )[:100],
                'started': integer(p.get('gcode_start_time')),
                'plate': printing_plate(p),
                'feeding': feeding_trays(p, device),
                'tags': spool_tags(p),
                'plan': None,  # These printers do not say how much a print will use.
                'print_error': self.last_print_error,
                'end': self.last_end,
            }


class FakeConnection(BambuConnection):
    """Development preview: replays sample reports instead of connecting (FORMA_FAKE_PRINTERS=1)."""

    def run(self):
        from printer_fixtures import fixture_for

        with self.lock:
            self.state = 'online'
        reports = fixture_for(self.preset)
        for report in reports:
            self.handle_payload(json.dumps(report).encode())
        while not self.stopping.wait(2):
            with self.lock:
                self.last_message = self.clock()


def test_connection(host, serial, code, client_factory=None, timeout=8, gate=None, port=PORT):
    """Short read-only check: connect, subscribe, wait for one report. Returns {result, message}."""
    conn = BambuConnection(
        {'id': 'test', 'host': host, 'serial': serial, 'access_code': code, 'port': port},
        client_factory=client_factory,
        gate=gate,
    )
    try:
        client = conn.client_factory()
        conn.configure(client)
        client.connect(host, port, keepalive=15)
    except (OSError, ssl.SSLError, socket.timeout, ValueError) as exc:
        return {
            'result': 'unreachable',
            'message': 'Can’t reach ' + host + ' on port 8883 (' + type(exc).__name__ + '). Check the IP address '
            'and that the printer is on.',
        }
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if client.loop(timeout=0.5) != 0:
                break
            if conn.state == 'auth_failed' or conn.last_message:
                break
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
    if conn.state == 'auth_failed':
        return {'result': 'auth_failed', 'message': 'The printer refused the access code.'}
    if conn.last_message:
        return {'result': 'online', 'message': 'Connected. The printer is sending its status.'}
    if conn.state == 'online':
        return {
            'result': 'no_data',
            'message': 'Connected, but no status arrived. Check the serial number (Settings → Device).',
        }
    return {'result': 'unreachable', 'message': 'The printer did not answer. Check the IP address.'}


# ---------- All printers ----------


class PrinterMonitor:
    """Keeps one connection per enabled printer in step with the printers table."""

    def __init__(self, db, connection_class=None, client_factory=None):
        self.db = db
        fake = os.environ.get('FORMA_FAKE_PRINTERS') == '1'
        self.fake = fake
        self.connection_class = connection_class or (FakeConnection if fake else BambuConnection)
        self.moonraker_class = None  # Chosen on first use; tests put their own here.
        self.client_factory = client_factory
        self.connections = {}
        self.running = False
        self.lock = threading.Lock()
        self.listeners = []  # called after every reload, e.g. to close removed cameras

    def rows(self):
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT * FROM printers ORDER BY name')]

    def start(self):
        self.running = True
        self.reload()

    def stop(self):
        self.running = False
        with self.lock:
            for conn in self.connections.values():
                conn.stop()
            self.connections.clear()

    def wanted(self, row):
        if not (row.get('conn_enabled') and row.get('host')):
            return False
        if row.get('conn_kind') == 'moonraker':
            return True  # The U1 has no serial number to match and usually no key.
        return row.get('conn_kind') == 'bambu' and row.get('serial') and (row.get('access_code') or self.fake)

    def class_for(self, row):
        if row.get('conn_kind') != 'moonraker':
            return self.connection_class
        if not self.moonraker_class:
            from printer_moonraker import FakeMoonraker, MoonrakerConnection

            self.moonraker_class = FakeMoonraker if self.fake else MoonrakerConnection
        return self.moonraker_class

    def reload(self):
        for listener in self.listeners:
            listener()
        if not self.running:
            return
        rows = {r['id']: r for r in self.rows() if self.wanted(r)}
        with self.lock:
            for id in list(self.connections):
                row = rows.get(id)
                conn = self.connections[id]
                if not row or conn.key() != self.class_for(row).row_key(row):
                    conn.stop()
                    del self.connections[id]
            for id, row in rows.items():
                if id not in self.connections:
                    conn = self.class_for(row)(row, client_factory=self.client_factory)
                    self.connections[id] = conn
                    conn.start()

    def status(self, row):
        """Public status for one printer row. Contains no secrets."""
        kind = row.get('conn_kind') or ''
        base = {
            'id': row['id'],
            'name': row['name'],
            'preset': row.get('preset', ''),
            'connection': {
                'kind': kind,
                'enabled': bool(row.get('conn_enabled')),
                'state': 'not_configured',
                'error': '',
                'updated_at': None,
                'stale': False,
            },
            'status': None,
        }
        if not kind:
            return base
        if not row.get('conn_enabled'):
            base['connection']['state'] = 'disabled'
            return base
        with self.lock:
            conn = self.connections.get(row['id'])
        if not conn:
            base['connection']['state'] = 'offline'
            base['connection']['error'] = 'Live status is not running.' if not self.running else ''
            return base
        connection, status = conn.snapshot()
        base['connection'].update(connection)
        base['status'] = status
        return base

    def all(self):
        return [self.status(r) for r in self.rows()]
