"""Filament spools: what prints use, which spool it comes off, and the owner's corrections."""

import copy
import io
import unittest

from printer_fixtures import P1S_FULL
from printer_status import spool_tags
from spools import pair_up, spool_label, used_by
from tests.test_file_plates import three_mf
from tests.test_print_history import RecorderCase

TAG = 'A1B2C3D4E5F60718A1B2C3D4E5F60718'
BLACK = {'material': 'PLA', 'brand': 'Bambu Lab', 'name': 'PLA Matte Charcoal', 'color': '#161616'}


def need(material, color, grams=10):
    return {'material': material, 'color': color, 'grams': grams}


def fed(material, color, first=None, last=None):
    return {'material': material, 'name': '', 'color': color, 'first': first, 'last': last}


class PairingTests(unittest.TestCase):
    def test_nearest_colour_of_the_same_material(self):
        slots = {'0:0': fed('PLA', '#F0F0F0'), '0:1': fed('PLA', '#101010'), '0:2': fed('PETG', '#101010')}
        needs = [need('PLA', '#000000'), need('PETG', '#000000'), need('PLA', '#FFFFFF')]
        self.assertEqual(pair_up(needs, slots), ['0:1', '0:2', '0:0'])

    def test_one_way_left_is_enough_whatever_the_colour(self):
        self.assertEqual(pair_up([need('PLA', '#00FF00')], {'0:3': fed('PLA', '#FF0000')}), ['0:3'])
        self.assertEqual(pair_up([need('', '')], {'external:254': fed('PLA', '')}), ['external:254'])

    def test_never_another_material(self):
        self.assertEqual(pair_up([need('PLA', '#000000')], {'0:0': fed('PETG', '#000000')}), [None])

    def test_unclear_stays_open(self):
        two = {'0:0': fed('PLA', '#FF0000'), '0:1': fed('PLA', '#0000FF')}
        self.assertEqual(pair_up([need('PLA', '#00FF00'), need('PLA', '#FFFF00')], two), [None, None])
        # The second filament was never seen feeding.
        self.assertEqual(pair_up([need('PLA', '#FF0000'), need('PLA', '#00FF00')], {'0:0': two['0:0']}), ['0:0', None])

    def test_a_spool_that_took_over_leaves_the_split_open(self):
        same = {'0:0': fed('PLA', '#161616'), '0:1': fed('PLA', '#161616')}
        self.assertEqual(pair_up([need('PLA', '#161616')], same), [None])


class UsedTests(unittest.TestCase):
    def rows(self, state='success', percent=100, slots=None, plan=None, needs=(), sizes=None):
        job = {'state': state, 'percent': percent}
        rows = used_by(job, {'slots': slots or {}, 'plan': plan}, list(needs), sizes or {})
        return [(r['slot'], r['grams'], bool(r['approx']), r['source']) for r in rows]

    def test_sources(self):
        slots = {'0:1': fed('PLA', '#161616', 35, 31)}
        needs = [need('PLA', '#161616', 40)]
        self.assertEqual(self.rows(slots=slots, needs=needs), [('0:1', 40, False, 'file')])
        self.assertEqual(self.rows('failed', 25, slots, needs=needs), [('0:1', 10, True, 'file')])
        self.assertEqual(self.rows(slots=slots, sizes={'0:1': 1000}), [('0:1', 40, True, 'measured')])
        self.assertEqual(self.rows(plan={'0:2': 7.5, '0:3': 0}, needs=needs), [('0:2', 7.5, False, 'printer')])

    def test_nothing_is_made_up(self):
        slots = {'0:1': fed('PLA', '#161616', 35, 31), '0:2': fed('PLA', '#FFFFFF', 50, 50)}
        self.assertEqual(self.rows(slots=slots, sizes={'0:1': 1000, '0:2': 1000}), [])
        self.assertEqual(self.rows(slots={'0:1': fed('PLA', '#161616')}, sizes={'0:1': 1000}), [])
        self.assertEqual(self.rows('unknown', 80, plan={'0:1': 10}), [])
        self.assertEqual(self.rows('cancelled', None, plan={'0:1': 10}), [])

    def test_names_and_tags(self):
        self.assertEqual(spool_label(BLACK), 'Bambu Lab PLA Matte Charcoal')
        self.assertEqual(spool_label({'brand': '', 'material': 'PETG', 'name': 'Blue'}), 'PETG Blue')
        tray = {'id': '1', 'tray_uuid': TAG.lower(), 'tray_weight': '1000'}
        blank = {'id': '2', 'tray_uuid': '0' * 32, 'tray_weight': '0'}
        report = {'ams': {'ams': [{'id': '0', 'tray': [tray, blank, None, {'id': '3', 'tray_uuid': 5}]}, 'x']}}
        self.assertEqual(spool_tags(report), {(0, 1): (TAG, 1000)})
        self.assertEqual(spool_tags({'ams': 3, 'vt_tray': []}), {})


class SpoolCase(RecorderCase):
    def add(self, status=201, **values):
        r = self.c.post('/api/spools', json={**BLACK, **values}, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json['ids'][0] if status == 201 else r.json['error']

    def edit(self, id, status=200, **values):
        r = self.c.patch('/api/spools/' + id, json=values, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)
        return r.json

    def overview(self):
        r = self.c.get('/api/filament')
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def spool(self, id):
        return next(s for s in self.overview()['spools'] if s['id'] == id)

    def left(self, id):
        return self.spool(id)['left_grams']

    def sliced_model(self, title='Benchy', grams='42.5', filaments=None):
        """A model whose 3MF was sliced: plate 1 needs this much black PLA."""
        filaments = filaments or f'<filament id="1" type="PLA" color="#161616" used_g="{grams}"/>'
        sliced = f'<config><plate><metadata key="index" value="1"/>{filaments}</plate></config>'
        id = self.model(title)
        r = self.c.post(
            f'/api/models/{id}/files',
            data={'files': (io.BytesIO(three_mf(sliced=sliced)), title + '.3mf')},
            headers=self.h,
            content_type='multipart/form-data',
        )
        self.assertEqual(r.status_code, 200, r.json)
        return id

    def trays(self, id, **tray_1):
        """The P1S reports its AMS with these changes to the second slot."""
        ams = copy.deepcopy(P1S_FULL['print']['ams'])
        ams['ams'][0]['tray'][1].update(tray_1)
        self.report(id, ams=ams)

    def finish(self, id, state='FINISH', percent=100):
        self.report(id, gcode_state=state, mc_percent=percent, mc_remaining_time=0)
        self.look()
        self.look(20)  # A failure waits a moment for its reason.

    def print_it(self, id, name='Benchy', state='FINISH', percent=100):
        self.start_print(id, name)
        self.run_for(id, 600, mc_percent=percent or 50)
        self.finish(id, state, percent)

    def loaded(self, **values):
        """A P1S with one spool in the slot that feeds the sample print."""
        printer = self.printer()
        self.idle(printer)
        spool = self.add(printer_id=printer, slot='0:1', **values)
        self.look()
        return printer, spool


class TrackingTests(SpoolCase):
    def test_a_finished_print_comes_off_its_spool(self):
        printer, spool = self.loaded(price=20)
        model = self.sliced_model()
        self.print_it(printer)
        self.assertEqual(self.left(spool), 957.5)
        r = self.c.get('/api/print-jobs').json
        (job,) = r['jobs']
        (used,) = job['usage']
        self.assertEqual((used['grams'], used['cost'], used['approx'], used['spool_id']), (42.5, 0.85, False, spool))
        self.assertEqual((r['summary']['grams'], r['summary']['cost'], r['summary']['currency']), (42.5, 0.85, 'USD'))
        self.assertEqual(self.overview()['attention'], [])
        (log,) = self.c.get(f'/api/models/{model}/prints').json
        self.assertEqual(log['filament'], 'Bambu Lab PLA Matte Charcoal (42 g)')
        (entry,) = self.c.get(f'/api/spools/{spool}/usage').json['usage']
        self.assertEqual((entry['print_name'], entry['grams']), ('Benchy', 42.5))

    def test_a_stopped_print_uses_its_share(self):
        printer, spool = self.loaded()
        self.sliced_model(grams='100')
        self.print_it(printer, state='FAILED', percent=30)
        self.assertEqual(self.left(spool), 970)
        self.assertTrue(self.c.get('/api/print-jobs').json['jobs'][0]['usage'][0]['approx'])

    def test_measured_by_the_printer_when_there_is_no_file(self):
        printer, spool = self.loaded(left_grams=350)
        self.start_print(printer, 'Unknown thing')
        self.run_for(printer, 300, mc_percent=40)
        self.trays(printer, remain=31)
        self.run_for(printer, 300, mc_percent=90)
        self.finish(printer)
        self.assertEqual(self.left(spool), 310)

    def test_unknown_amounts_wait_for_the_owner(self):
        printer, spool = self.loaded()
        self.print_it(printer, 'Mystery')
        self.assertEqual(self.left(spool), 1000)
        (job,) = self.overview()['attention']
        self.assertEqual((job['name'], job['usage']), ('Mystery', []))
        url = f'/api/print-jobs/{job["id"]}/filament'
        bad = self.c.put(url, json={'items': [{'spool_id': 'nope', 'grams': 5}]}, headers=self.h)
        self.assertEqual(bad.status_code, 400)
        r = self.c.put(url, json={'items': [{'spool_id': spool, 'grams': 25}]}, headers=self.h)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual((self.left(spool), self.overview()['attention']), (975, []))
        # Corrected again: the first figure is given back.
        used = self.c.get('/api/print-jobs').json['jobs'][0]['usage'][0]
        self.c.put(url, json={'items': [{'id': used['id'], 'spool_id': spool, 'grams': 30}]}, headers=self.h)
        self.assertEqual(self.left(spool), 970)
        self.c.put(url, json={'items': []}, headers=self.h)
        self.assertEqual(self.left(spool), 1000)

    def test_known_grams_without_a_spool(self):
        printer = self.printer()
        self.idle(printer)
        other = self.add()  # On the shelf, so Forma cannot say which spool was used.
        self.sliced_model()
        self.print_it(printer)
        (job,) = self.overview()['attention']
        self.assertEqual([(u['grams'], u['spool_id'], u['name']) for u in job['usage']], [(42.5, None, 'PLA Matte')])
        r = self.c.put(f'/api/print-jobs/{job["id"]}/filament', json={'skip': True}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual((self.overview()['attention'], self.left(other)), ([], 1000))
        self.assertEqual(self.overview()['recent']['grams'], 42.5)  # Used is used, whichever spool it was.

    def test_nobody_is_asked_before_the_first_spool(self):
        printer = self.printer()
        self.idle(printer)
        self.print_it(printer)
        self.add()
        self.assertEqual(self.overview()['attention'], [])

    def test_a_print_cancelled_at_once_is_not_asked_about(self):
        printer, spool = self.loaded()
        self.start_print(printer)
        self.finish(printer, 'FAILED', 0)
        self.assertEqual((self.overview()['attention'], self.left(spool)), ([], 1000))

    def test_low_spool_alert_once(self):
        printer, spool = self.loaded(left_grams=230)
        self.sliced_model(grams='50')
        lows = lambda: [a['title'] + ': ' + a['message'] for a, _ in self.sent if a['event'] == 'low']
        self.print_it(printer)
        self.assertEqual(lows(), [])
        self.print_it(printer)
        self.assertEqual(lows(), ['Bambu Lab PLA Matte Charcoal is running low: 130 g left'])
        self.print_it(printer)
        self.assertEqual((len(lows()), self.left(spool), self.spool(spool)['low']), (1, 80, True))

    def test_low_alert_can_be_off(self):
        printer, _ = self.loaded(left_grams=160)
        self.sliced_model(grams='50')
        r = self.c.patch('/api/alerts', json={'events': {'low': False}}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        self.print_it(printer)
        self.assertEqual([a for a, _ in self.sent if a['event'] == 'low'], [])

    def test_removing_history_keeps_the_filament_used(self):
        printer, spool = self.loaded()
        self.sliced_model()
        self.print_it(printer)
        job = self.jobs()[0]
        self.assertEqual(self.c.delete('/api/print-jobs/' + job['id'], headers=self.h).status_code, 200)
        self.assertEqual(self.left(spool), 957.5)


class SlotTests(SpoolCase):
    def where(self, id):
        s = self.spool(id)
        return s['printer_id'], s['slot']

    def test_a_swapped_spool_is_noticed_but_a_flicker_is_not(self):
        printer, spool = self.loaded()
        self.trays(printer, tray_color='FFFFFFFF')
        self.look()
        self.look()
        self.trays(printer)
        self.look()
        self.assertEqual(self.where(spool), (printer, '0:1'))
        self.trays(printer, tray_type='')  # Taken out for a while.
        for _ in range(5):
            self.look()
        self.assertEqual(self.where(spool), (printer, '0:1'))
        self.trays(printer, tray_color='FFFFFFFF')
        for _ in range(3):
            self.look()
        self.assertEqual(self.where(spool), (None, ''))

    def test_a_tagged_spool_is_followed(self):
        first, second = self.printer(), self.printer('H2S', '01P00A000000002')
        self.idle(first)
        self.idle(second)
        self.trays(first, tray_uuid=TAG)
        spool = self.add(printer_id=first, slot='0:1')
        self.look()
        self.trays(first, tray_type='', tray_uuid='')
        self.trays(second, tray_uuid=TAG)
        for _ in range(3):
            self.look()
        self.assertEqual(self.where(spool), (second, '0:1'))
        self.assertNotIn(TAG, self.c.get('/api/filament').text)

    def test_one_spool_per_slot(self):
        printer, old = self.loaded()
        new = self.add(printer_id=printer, slot='0:1', copies=2)
        self.assertEqual((self.where(old), self.where(new)), ((None, ''), (printer, '0:1')))
        self.edit(new, finished=True)
        self.assertEqual(self.where(new), (None, ''))
        self.edit(old, printer_id=printer, slot='external:254')
        self.assertEqual(self.where(old), (printer, 'external:254'))
        self.edit(old, 400, printer_id=printer, slot='../1')
        self.edit(old, 400, printer_id='nope', slot='0:1')
        self.edit(old, printer_id=None, slot='')
        self.assertEqual(self.where(old), (None, ''))

    def test_loaded_slots_and_live_page(self):
        printer, spool = self.loaded(left_grams=100)
        (p,) = self.overview()['printers']
        labels = {s['slot']: s['label'] for s in p['slots']}
        self.assertEqual((labels['0:1'], labels['external:254']), ('AMS A · Slot 2', 'External spool'))
        for url in ('/api/printers/status', f'/api/printers/{printer}/status'):
            r = self.c.get(url).json
            status = (r.get('printer') or r['printers'][0])['status']
            tray = status['ams']['units'][0]['trays'][1]
            self.assertEqual(
                tray['spool'],
                {'id': spool, 'label': 'Bambu Lab PLA Matte Charcoal', 'left_grams': 100, 'low': True},
            )
            self.assertNotIn('spool', status['ams']['units'][0]['trays'][0])


class ShelfTests(SpoolCase):
    def test_weighing_a_spool(self):
        spool = self.add(price=30)
        self.edit(spool, left_grams=640)
        self.assertEqual(self.left(spool), 640)
        self.edit(spool, left_grams=700, name='PLA Matte Ash')
        self.assertEqual((self.left(spool), self.spool(spool)['label']), (700, 'Bambu Lab PLA Matte Ash'))
        self.assertEqual(self.overview()['recent'], {'days': 30, 'grams': 0, 'cost': None})

    def test_a_price_added_later_counts(self):
        printer, spool = self.loaded()
        self.sliced_model(grams='100')
        self.print_it(printer)
        cost = lambda: self.c.get('/api/print-jobs').json['summary']['cost']
        self.assertIsNone(cost())
        self.edit(spool, price=25)
        self.assertEqual(cost(), 2.5)
        self.assertEqual(self.c.delete('/api/spools/' + spool, headers=self.h).status_code, 200)
        self.assertEqual((cost(), self.overview()['spools']), (2.5, []))

    def test_several_at_once_and_settings(self):
        self.add(copies=3)
        self.assertEqual(len(self.overview()['spools']), 3)
        r = self.c.patch('/api/filament/settings', json={'low_grams': 1200, 'currency': 'EUR'}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        o = self.overview()
        self.assertEqual((o['settings']['currency'], all(s['low'] for s in o['spools'])), ('EUR', True))
        self.edit(o['spools'][0]['id'], low_grams=0)
        self.assertFalse(self.overview()['spools'][0]['low'])
        r = self.c.patch('/api/filament/settings', json={'currency': '<b>'}, headers=self.h)
        self.assertEqual(r.status_code, 400)

    def test_what_the_owner_types_is_checked(self):
        for bad in (
            {'material': ''},
            {'color': 'red'},
            {'net_grams': 0},
            {'net_grams': True},
            {'left_grams': -1},
            {'left_grams': 'lots'},
            {'price': -5},
            {'copies': 0},
            {'copies': 51},
            {'printer_id': 'x'},
            {'slot': '0:1'},
        ):
            with self.subTest(bad):
                self.add(400, **bad)
        self.assertEqual(self.overview()['spools'], [])
        self.assertEqual(self.c.patch('/api/spools/none', json={}, headers=self.h).status_code, 404)
        self.assertEqual(self.c.post('/api/spools', json=BLACK).status_code, 403)  # no request header


if __name__ == '__main__':
    unittest.main()
