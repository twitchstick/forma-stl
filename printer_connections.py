"""Connection settings for live printer status (read-only).

A printer row may carry how Forma reaches it on the network: 'bambu' for Bambu Lab
LAN MQTT, or 'moonraker' for the Snapmaker U1, whose optional API key is kept in
the access code column.

The access code is a secret. It is stored in the database (the printer needs it
to accept a connection) but is never returned by the API, written to logs or
included in error messages or the catalog export. Responses carry
has_access_code instead.
"""

import ipaddress
import re

from migrations import add_columns

KINDS = ('', 'bambu', 'moonraker')
CONNECTION_COLUMNS = {
    'conn_kind': "TEXT NOT NULL DEFAULT ''",
    'host': "TEXT NOT NULL DEFAULT ''",
    'serial': "TEXT NOT NULL DEFAULT ''",
    'access_code': "TEXT NOT NULL DEFAULT ''",
    'conn_enabled': 'INTEGER NOT NULL DEFAULT 0',
}
SECRET_FIELDS = ('access_code',)
HOST_LABEL = re.compile(r'^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$')
SERIAL = re.compile(r'^[A-Za-z0-9]{6,32}$')
# Printable ASCII without spaces; the camera login packet allows at most 32 bytes.
ACCESS_CODE = re.compile(r'^[!-~]{4,32}$')


def add_connection_columns(c):
    add_columns(c, 'printers', CONNECTION_COLUMNS)


def clean_host(value):
    if value in (None, ''):
        return ''
    if not isinstance(value, str):
        raise ValueError('Enter the printer’s IP address or network name.')
    host = value.strip()
    if not host:
        return ''
    if len(host) > 253 or any(ch in host for ch in '/:@?#[] \\'):
        raise ValueError('Enter only the printer’s IP address or network name, like 192.168.1.57 (no http:// or port).')
    if re.fullmatch(r'[0-9.]+', host):
        try:
            return str(ipaddress.IPv4Address(host))
        except ValueError:
            raise ValueError('That IP address is not valid. Use four numbers from 0 to 255, like 192.168.1.57.')
    labels = host.rstrip('.').split('.')
    if not all(HOST_LABEL.match(label) for label in labels):
        raise ValueError('That network name is not valid. Use letters, numbers and hyphens, like printer.local.')
    return host.rstrip('.').lower()


def clean_serial(value):
    if value in (None, ''):
        return ''
    if not isinstance(value, str):
        raise ValueError('Enter the printer’s serial number.')
    serial = value.strip().upper()
    if serial and not SERIAL.match(serial):
        raise ValueError('The serial number should be 6 to 32 letters and numbers, as shown in Settings → Device.')
    return serial


def clean_access_code(value):
    # Never echo the value back in a message.
    if not isinstance(value, str):
        raise ValueError('Enter the access code as text.')
    code = value.strip()
    if not ACCESS_CODE.match(code):
        raise ValueError('The access code should be 4 to 32 letters, numbers or symbols with no spaces.')
    return code


def connection_values(payload, old=None):
    """Validated connection columns for an insert (old=None) or a partial update.

    The stored access code is kept when the field is omitted or blank; send
    clear_access_code=true to remove it.
    """
    old = old or {}

    def pick(name, cleaner, default=''):
        return cleaner(payload[name]) if name in payload else old.get(name, default)

    kind = payload.get('conn_kind', old.get('conn_kind', ''))
    if kind is None:
        kind = ''
    if kind not in KINDS:
        raise ValueError('Choose a supported connection type.')
    host = pick('host', clean_host)
    serial = pick('serial', clean_serial)
    enabled = payload.get('conn_enabled', bool(old.get('conn_enabled', 0)))
    if isinstance(enabled, str) and enabled in ('on', 'true', '1', 'false', '0', ''):
        enabled = enabled in ('on', 'true', '1')
    if not isinstance(enabled, bool):
        raise ValueError('Use true or false for the connection switch.')
    code = old.get('access_code', '')
    if payload.get('clear_access_code') is True or (
        old and kind != old.get('conn_kind') and 'moonraker' in (kind, old.get('conn_kind'))
    ):
        # One printer's access code must never be sent to another kind as its key.
        code = ''
    supplied = payload.get('access_code')
    if supplied not in (None, ''):
        code = clean_access_code(supplied)
    if kind == 'moonraker' and enabled and not host:
        raise ValueError('To connect, add the printer’s IP address.')
    if kind == 'bambu' and enabled:
        missing = [
            label for label, v in (('IP address', host), ('serial number', serial), ('access code', code)) if not v
        ]
        if missing:
            raise ValueError('To connect, add the printer’s ' + ' and '.join(missing) + '.')
    return {
        'conn_kind': kind,
        'host': host,
        'serial': serial,
        'access_code': code,
        'conn_enabled': int(enabled and kind != ''),
    }


def public_printer(row):
    """A printer row as the API returns it: every secret removed."""
    p = dict(row)
    has_code = bool(p.get('access_code'))
    for name in SECRET_FIELDS:
        p.pop(name, None)
    p['has_access_code'] = has_code
    p['conn_enabled'] = bool(p.get('conn_enabled'))
    return p
