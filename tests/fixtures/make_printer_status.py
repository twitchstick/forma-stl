"""Writes printer_status.json: the /api/printers/status shape the client tests use.

test_printer_status checks the file still matches the server, so the two cannot drift.
Run: python tests/fixtures/make_printer_status.py
"""

import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

import printer_moonraker  # noqa: E402
from printer_fixtures import H2D_REPORT, P1S_DELTAS, P1S_FULL, U1_DETAILS, U1_STATUS  # noqa: E402
from printer_status import merge, normalise  # noqa: E402

NOW = 1_800_000_000.0


def connection(state, kind='bambu', enabled=True, error='', stale=False):
    return {
        'kind': kind,
        'enabled': enabled,
        'state': state,
        'error': error,
        'updated_at': '2027-01-15T08:00:00Z' if state == 'online' else None,
        'stale': stale,
    }


def build():
    p1s = {}
    for report in [P1S_FULL, *P1S_DELTAS]:
        merge(p1s.setdefault('print', {}), copy.deepcopy(report['print']))
    return {
        'printers': [
            {
                'id': 'h2d',
                'name': 'Bambu Lab H2D',
                'preset': 'h2d',
                'connection': connection('online'),
                'status': normalise(copy.deepcopy(H2D_REPORT), NOW, 'h2d'),
            },
            {
                'id': 'p1s',
                'name': 'Bambu Lab P1S',
                'preset': 'p1s',
                'connection': connection('online', stale=True),
                'status': normalise(p1s, NOW, 'p1s'),
            },
            {
                'id': 'h2s',
                'name': 'Bambu Lab H2S',
                'preset': 'h2s',
                'connection': connection('auth_failed', error='The printer refused the access code.'),
                'status': None,
            },
            {
                'id': 'u1',
                'name': 'Snapmaker <U1>',
                'preset': 'u1',
                'connection': connection('not_configured', kind='', enabled=False),
                'status': None,
            },
            {
                'id': 'u1-live',
                'name': 'Snapmaker U1 live',
                'preset': 'u1',
                'connection': connection('online', kind='moonraker'),
                'status': printer_moonraker.normalise(copy.deepcopy(U1_STATUS), U1_DETAILS, NOW),
            },
        ],
        'now': '2027-01-15T08:00:00Z',
        'poll_seconds': 3,
    }


if __name__ == '__main__':
    (HERE / 'printer_status.json').write_text(json.dumps(build(), indent=1, ensure_ascii=False) + '\n')
