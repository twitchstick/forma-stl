"""New rolls: matching Bambu Lab tags, asking which spool is in a slot, one more of the same, and labels."""

import unittest

from spool_slots import best_match, fits
from tests.test_spools import TAG, SpoolCase

OTHER = 'F' * 32
MATTE = {'tray_uuid': TAG}  # The sample printer's second slot holds black PLA Matte.


class MatchTests(unittest.TestCase):
    def test_what_the_printer_is_set_to(self):
        spool = {'material': 'PLA+/Pro', 'color': '#C12E1F'}
        self.assertTrue(fits(spool, 'PLA|#D02020'))
        self.assertFalse(fits(spool, 'PETG|#D02020'))
        self.assertFalse(fits(spool, 'PLA|#0000FF'))
        self.assertFalse(fits(spool, 'PLA|'))
        self.assertFalse(fits({'material': 'PLA', 'color': ''}, 'PLA|#D02020'))

    def test_a_tag_names_the_filament(self):
        def spool(label, color):
            return {'label': label, 'color': color}

        basic, matte = spool('Bambu Lab PLA Basic Black', '#000000'), spool('Bambu Lab PLA Matte Charcoal', '#000000')
        other, gray = spool('SUNLU PLA Matte Black', '#000000'), spool('Bambu Lab PLA Matte Ash', '#9B9EA0')
        shelf = [basic, matte, other, gray]
        slot = {'name': 'PLA Matte', 'material': 'PLA', 'color': '#050505'}
        self.assertEqual(best_match(shelf, slot), ([matte], False))
        self.assertEqual(best_match(shelf, {**slot, 'color': '#FF0000'}), ([], False))
        self.assertTrue(best_match(shelf, {**slot, 'name': 'PLA'})[1])  # Basic or Matte?
        self.assertEqual(best_match(shelf, {**slot, 'color': ''}), ([], False))


class SlotCase(SpoolCase):
    def looks(self, count=3):
        for _ in range(count):
            self.look()

    def notes(self):
        return self.overview()['notes']

    def note(self, action, printer, slot='0:1', status=200):
        body = {'action': action, 'printer_id': printer, 'slot': slot}
        r = self.c.post('/api/filament/notes', json=body, headers=self.h)
        self.assertEqual(r.status_code, status, r.json)

    def ready(self):
        printer = self.printer()
        self.idle(printer)
        return printer

    def swap(self, printer, **tray):
        """The roll comes out for a while and another goes in."""
        self.trays(printer, tray_type='', tray_uuid='')
        self.looks()
        self.trays(printer, **tray)
        self.looks()

    def questions(self):
        return [a['message'] for a, _ in self.sent if a['event'] == 'spool']


class TagTests(SlotCase):
    def test_a_new_tag_takes_the_spool_from_the_shelf(self):
        printer = self.ready()
        full, opened = self.add(), self.add(left_grams=350)
        self.add(name='PLA Matte Ash', color='#9B9EA0')
        self.trays(printer, **MATTE, remain=100)
        self.looks()
        spool = self.spool(full)
        self.assertEqual((spool['printer_id'], spool['slot'], spool['tagged']), (printer, '0:1', True))
        (note,) = self.notes()
        self.assertEqual((note['kind'], note['spool_id'], note['measured']), ('matched', full, None))
        self.assertEqual((self.spool(opened)['slot'], self.questions()), ('', []))
        self.assertNotIn(TAG, self.c.get('/api/filament').text)
        self.note('ok', printer)
        self.looks()
        self.assertEqual(self.notes(), [])

    def test_the_nearest_weight_wins_and_the_printer_corrects_it(self):
        printer = self.ready()
        full, opened = self.add(), self.add(left_grams=500)
        self.trays(printer, **MATTE, remain=40)
        self.looks()
        self.assertEqual((self.left(opened), self.spool(opened)['slot'], self.left(full)), (400, '0:1', 1000))
        self.assertEqual(self.notes()[0]['measured'], 400)
        self.assertEqual(self.overview()['recent']['grams'], 0)

        self.note('undo', printer)
        spool = self.spool(opened)
        self.assertEqual((spool['left_grams'], spool['slot'], spool['tagged']), (500, '', False))
        self.assertEqual([n['kind'] for n in self.notes()], ['which'])
        self.looks(5)  # Not matched again behind the owner's back.
        self.assertEqual([n['kind'] for n in self.notes()], ['which'])
        self.edit(full, printer_id=printer, slot='0:1')
        self.looks()
        self.assertEqual((self.spool(full)['tagged'], self.notes()), (True, []))
        self.note('undo', printer, status=409)

    def test_a_filament_that_is_new_is_added(self):
        printer = self.ready()
        self.add(material='PETG', name='PETG HF Red', color='#D9583B')
        self.trays(printer, **MATTE, remain=90, tray_weight='500')
        self.looks()
        (new,) = [s for s in self.overview()['spools'] if s['material'] == 'PLA']
        self.assertEqual((new['label'], new['color']), ('Bambu Lab PLA Matte', '#161616'))
        self.assertEqual((new['net_grams'], new['left_grams'], new['slot']), (500, 450, '0:1'))
        self.assertEqual(self.notes()[0]['kind'], 'added')
        self.note('undo', printer)
        self.assertEqual(len(self.overview()['spools']), 1)
        self.assertEqual((self.notes()[0]['kind'], self.notes()[0]['spool_id']), ('which', None))

    def test_one_bought_again_is_named_like_the_last(self):
        printer = self.ready()
        self.edit(self.add(price=20), finished=True)
        self.add(material='PETG', name='PETG HF Red', color='#D9583B')
        self.trays(printer, **MATTE)
        self.looks()
        (new,) = [s for s in self.overview()['spools'] if s['slot']]
        self.assertEqual((new['label'], new['price']), ('Bambu Lab PLA Matte Charcoal', 20))

    def test_nothing_happens_without_spools(self):
        printer = self.ready()
        self.trays(printer, **MATTE)
        self.looks()
        self.swap(printer, tray_color='FFFFFFFF')
        self.assertEqual((self.overview()['spools'], self.notes(), self.questions()), ([], [], []))
        # Once the owner adds spools, the tagged roll that is already loaded is matched.
        self.swap(printer, **MATTE)
        spool = self.add()
        self.look()
        self.assertEqual(self.spool(spool)['slot'], '0:1')

    def test_the_owner_overrules_a_tag(self):
        printer = self.ready()
        first, second = self.add(), self.add()
        self.trays(printer, **MATTE)
        self.looks()
        self.edit(second, printer_id=printer, slot='0:1')
        self.looks(5)
        self.assertEqual((self.spool(first)['slot'], self.spool(second)['slot']), ('', '0:1'))
        self.assertEqual((self.spool(first)['tagged'], self.spool(second)['tagged']), (False, True))


class QuestionTests(SlotCase):
    def test_what_was_there_before_is_not_asked_about(self):
        self.ready()
        self.add()
        self.looks(6)
        self.assertEqual((self.notes(), self.questions()), ([], []))

    def test_a_new_roll_is_asked_about_once(self):
        printer, black = self.loaded()
        white = self.add(name='White', color='#FFFFFF')
        self.looks()
        self.c.patch('/api/filament/settings', json={'address': 'http://nas.test:8080/'}, headers=self.h)
        self.swap(printer, tray_color='FFFFFFFF', tray_sub_brands='')
        self.looks(5)
        self.assertEqual(self.questions(), ['AMS A · Slot 2 · PLA'])
        alert = self.sent[-1][0]
        self.assertEqual(
            (alert['title'], alert['url']), ('Which spool is in Shelf P1S?', 'http://nas.test:8080/filament')
        )
        (note,) = self.notes()
        self.assertEqual((note['kind'], note['label'], note['color']), ('which', 'AMS A · Slot 2', '#FFFFFF'))
        self.assertEqual(self.spool(black)['slot'], '')
        self.edit(white, printer_id=printer, slot='0:1')
        self.looks()
        self.assertEqual((self.notes(), self.spool(white)['slot']), ([], '0:1'))

    def test_the_same_again_is_only_asked_when_another_looks_alike(self):
        printer, spool = self.loaded()
        self.looks()
        self.swap(printer)
        self.assertEqual((self.notes(), self.spool(spool)['slot']), ([], '0:1'))
        twin = self.add()
        self.swap(printer)
        (note,) = self.notes()
        self.assertEqual((note['kind'], note['spool_id'], self.spool(spool)['slot']), ('same', spool, '0:1'))
        self.note('ok', printer)
        self.looks(5)
        self.assertEqual((self.notes(), self.spool(twin)['slot']), ([], ''))

    def test_a_late_answer_moves_the_prints(self):
        printer, spool = self.loaded(price=20)
        twin = self.add(price=30)
        self.looks()
        self.swap(printer)
        self.sliced_model(grams='100')
        self.print_it(printer)
        self.assertEqual((self.left(spool), self.left(twin)), (900, 1000))
        self.edit(twin, printer_id=printer, slot='0:1')
        self.assertEqual((self.left(spool), self.left(twin)), (1000, 900))
        self.assertEqual(self.c.get('/api/print-jobs').json['summary']['cost'], 3)

    def test_an_unanswered_print_is_settled_by_the_answer(self):
        printer, spool = self.loaded()
        self.looks()
        self.edit(spool, printer_id=None, slot='')
        self.swap(printer)
        self.sliced_model(grams='100')
        self.print_it(printer)
        self.assertEqual(len(self.overview()['attention']), 1)
        self.edit(spool, printer_id=printer, slot='0:1')
        self.assertEqual((self.overview()['attention'], self.left(spool)), ([], 900))

    def test_choosing_the_spool_before_setting_its_color(self):
        printer, black = self.loaded()
        red = self.add(brand='SUNLU', name='Red', color='#BC2726')
        self.looks()
        self.edit(red, printer_id=printer, slot='0:1')
        self.look()  # The printer still says black.
        self.trays(printer, tray_color='C12E1FFF', tray_sub_brands='')
        self.looks(5)
        self.assertEqual((self.spool(red)['slot'], self.spool(black)['slot'], self.notes()), ('0:1', '', []))

    def test_an_emptied_slot_stops_asking(self):
        printer, _ = self.loaded()
        self.looks()
        self.swap(printer, tray_color='FFFFFFFF')
        self.assertEqual(len(self.notes()), 1)
        self.trays(printer, tray_type='')
        self.looks()
        self.assertEqual(self.notes(), [])

    def test_bad_answers(self):
        printer = self.ready()
        self.note('maybe', printer, status=400)
        self.note('ok', 'nope', status=400)
        self.note('undo', printer, status=409)


class AnotherTests(SpoolCase):
    def test_one_more_of_the_same(self):
        printer, old = self.loaded(price=20, notes='Color number 11101', left_grams=30)
        self.edit(old, finished=True)
        r = self.c.post(f'/api/spools/{old}/another', headers=self.h)
        self.assertEqual(r.status_code, 201)
        new = self.spool(r.json['id'])
        self.assertEqual(
            (new['label'], new['price'], new['notes']), (self.spool(old)['label'], 20, 'Color number 11101')
        )
        self.assertEqual((new['left_grams'], new['slot'], new['finished_at'], new['tagged']), (1000, '', None, False))
        self.assertEqual(self.c.post('/api/spools/none/another', headers=self.h).status_code, 404)
        self.assertEqual(self.c.post(f'/api/spools/{old}/another').status_code, 403)


class LabelTests(SpoolCase):
    def test_the_code_and_its_page(self):
        spool = self.add()
        r = self.c.get(f'/api/spools/{spool}/qr.svg?address=http://192.168.1.20:8080')
        self.assertEqual((r.status_code, r.mimetype), (200, 'image/svg+xml'))
        self.assertIn('<svg', r.text)
        for bad in ('', 'javascript:alert(1)', 'http://a/b', 'http://a"><script>', 'ftp://a', 'http://u:p@host'):
            r = self.c.get(f'/api/spools/{spool}/qr.svg', query_string={'address': bad})
            self.assertEqual(r.status_code, 400, bad)
            r = self.c.patch('/api/filament/settings', json={'address': bad}, headers=self.h)
            self.assertEqual(r.status_code, 400 if bad else 200, bad)
        self.assertEqual(self.c.get('/api/spools/none/qr.svg?address=http://a').status_code, 404)
        for page in (f'/s/{spool[:8]}', '/filament/labels?spools=' + spool):
            r = self.c.get(page)
            self.assertEqual((r.status_code, r.mimetype), (200, 'text/html'))
            r.close()


if __name__ == '__main__':
    unittest.main()
