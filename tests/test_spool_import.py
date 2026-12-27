"""Importing the spool list exported from 3D Filament Profiles."""

import unittest

from spools import spool_label
from tests.test_spools import SpoolCase

HEADER = (
    'short_code,brand,material,material_type,color,rgb,td_value,notes,location,remaining_grams,empty_spool_weight,'
    'filament_id,spool_url,updated_at,spool_purchase_date,spool_last_dried_date,spool_spool_type,'
    'spool_preferred_bed_temp,spool_preferred_nozzle_temp'
)


def line(code, color='Black (10101)', left='1000', brand='Bambu Lab', material='PLA', kind='Basic', **more):
    rgb, notes, place = more.get('rgb', '#000000'), more.get('notes', ''), more.get('place', 'Shelf')
    return f'{code},{brand},{material},{kind},{color},{rgb},0.6,{notes},{place},{left},240,115,https://x.test,,,,,,'


def export(*lines):
    return '\ufeff' + '\r\n'.join([HEADER, *lines]) + '\r\n'


class ImportTests(SpoolCase):
    def bring(self, csv, status=200, **more):
        r = self.c.post('/api/spools/import', json={'csv': csv, **more}, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json if status == 200 else r.json['error']

    def shelf(self):
        return {s['label']: s for s in self.overview()['spools']}

    def test_looking_adds_nothing_and_saving_adds_once(self):
        csv = export(line('aaa'), line('bbb', left='748'), line('ccc', left='0', place='Empty'))
        found = self.bring(csv)
        self.assertEqual(
            [(i['left_grams'], i['used_up']) for i in found['items']], [(1000, False), (748, False), (0, True)]
        )
        self.assertEqual((found['added'], found['already'], self.overview()['spools']), (0, 0, []))

        self.assertEqual(self.bring(csv, save=True)['added'], 2)
        self.assertEqual(sorted(s['left_grams'] for s in self.overview()['spools']), [748, 1000])
        again = self.bring(csv, save=True)
        self.assertEqual((again['added'], again['already'], len(again['items'])), (0, 2, 1))
        # The used-up one can still be added later.
        self.assertEqual(self.bring(csv, save=True, used_up=True)['added'], 1)
        (gone,) = [s for s in self.overview()['spools'] if s['finished_at']]
        self.assertEqual((gone['left_grams'], gone['net_grams'], gone['low']), (0, 1000, False))
        self.assertNotIn('ref', gone)

    def test_details(self):
        self.bring(
            export(
                line('a1', notes='"Dry it, please"', place='Box 2'),
                line('a2', 'Frozen (51900)', material='TPU', kind='90A', rgb='"#FFFFFF,#40B6E4"'),
                line('a3', 'BLACK', brand='Insignia', material='PETG', kind="'-- Other --", rgb='#070908'),
                line('a4', 'Olive Green', brand='iSanmate', material='PETG', kind='Translucent', rgb=''),
                line('a5', 'Platinum', brand='ELEGOO', left='2500'),
            ),
            save=True,
        )
        shelf = self.shelf()
        self.assertEqual(
            sorted(shelf),
            [
                'Bambu Lab PLA Basic Black',
                'Bambu Lab TPU 90A Frozen',
                'ELEGOO PLA Basic Platinum',
                'Insignia PETG BLACK',
                'iSanmate PETG Translucent Olive Green',
            ],
        )
        self.assertEqual(
            shelf['Bambu Lab PLA Basic Black']['notes'], 'Dry it, please\nColor number 10101\nLocation: Box 2'
        )
        self.assertEqual(shelf['Bambu Lab TPU 90A Frozen']['color'], '#FFFFFF')
        self.assertEqual(shelf['iSanmate PETG Translucent Olive Green']['color'], '')
        self.assertEqual(shelf['ELEGOO PLA Basic Platinum']['net_grams'], 2500)

    def test_lines_that_cannot_be_used_are_named(self):
        csv = export(
            line('ok'), line(''), line('b', left=''), line('c', material=''), line('d', left='-5'), line('e', left='nan'),
            line('f', left='inf'), line('ok'),
        )  # fmt: skip
        r = self.bring(csv, save=True)
        self.assertEqual((r['added'], r['already']), (1, 1))
        self.assertEqual([p['line'] for p in r['problems']], [3, 4, 5, 6, 7, 8])
        self.assertIn('how much is left', r['problems'][1]['message'])

    def test_other_files_are_refused(self):
        for csv in ('', None, 5, 'name,grams\nBlack,3\n', '\x00\x01'):
            self.bring(csv, 400)
        self.assertIn('Export My Spools', self.bring('a,b\n1,2\n', 400))
        self.assertIn('too large', self.bring('x' * 2_000_001, 400))
        self.bring(export(line('a')), 400, save='yes')
        self.assertEqual(self.overview()['spools'], [])

    def test_platinum_is_not_pla(self):
        spool = {'brand': '', 'material': 'PLA', 'name': 'Platinum'}
        self.assertEqual(spool_label(spool), 'PLA Platinum')
        self.assertEqual(spool_label({**spool, 'name': 'PLA+ Black'}), 'PLA+ Black')


if __name__ == '__main__':
    unittest.main()
